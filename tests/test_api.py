from __future__ import annotations

import dataclasses
import html
import http.client
import json
import os
import re
import shutil
import socket
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import structlog

import leckerli.server.api as api
from leckerli import __version__
from leckerli import logging as log_config
from leckerli.activity import DISPENSE, Activity
from leckerli.lib.camera import FrameSource, Picamera2Source
from leckerli.server.recorder import Reason
from leckerli.settings import SECTIONS, Settings
from tests.helpers import (
    FAKE_ENCODER_FACTORY,
    FAKE_OUTPUT_FACTORY,
    WWW_DIR,
    BrokenSource,
    FakeCamera,
    FakeJournal,
    FakeJpegSource,
    FakeSource,
    jpeg,
    last_app,
    start_server,
    wait_until,
)

# The headers of a request from the page, and of one from a program.
PAGE = {"HX-Request": "true"}
PROGRAM = {"Content-Type": "application/json"}


def request(
    port: int,
    method: str,
    path: str,
    *,
    amount: int | None = None,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str, bytes]:
    connection = http.client.HTTPConnection("localhost", port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        content_type = response.headers.get("Content-Type", "")
        body = response.read(amount) if amount is not None else response.read()
        return response.status, content_type, body
    finally:
        connection.close()


def status_and_headers(
    port: int, method: str, path: str, *, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str]]:
    """Send a request and return the status and the headers, by lower-case name.

    The body is not read, so this works for the endless stream of `/video` too.

    Args:
        port: The port of the server.
        method: The HTTP method.
        path: The path of the request.
        headers: The headers of the request.

    Returns:
        The status code and the headers of the response.
    """
    connection = http.client.HTTPConnection("localhost", port, timeout=5)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response.status, {name.lower(): value for name, value in response.getheaders()}
    finally:
        connection.close()


def test_serves_the_index_page(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, content_type, _ = request(port, "GET", "/")

    assert (status, content_type.startswith("text/html")) == (200, True)


def test_serves_the_settings_page(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, content_type, _ = request(port, "GET", "/settings")

    assert (status, content_type.startswith("text/html")) == (200, True)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/settings",
        "/recordings",
        "/activity",
        "/system",
        "/app.css",
        "/vendor/htmx.min.js",
        "/favicon.svg",
    ],
)
def test_page_files_are_asked_for_again_on_every_load(tmp_path: Path, path: str) -> None:
    port = start_server(None, tmp_path)

    status, headers = status_and_headers(port, "GET", path)

    # Without the header a browser keeps a copy for as long as it sees fit,
    # and an update of the device would not reach it.
    assert status == 200
    assert headers["cache-control"] == "no-cache"
    assert "last-modified" in headers


def test_an_unchanged_file_is_answered_with_304(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)
    _, headers = status_and_headers(port, "GET", "/app.css")

    # What a browser asks on every load.
    status, _ = status_and_headers(
        port, "GET", "/app.css", headers={"If-Modified-Since": headers["last-modified"]}
    )

    assert status == 304


def test_a_file_that_was_updated_is_sent_again(tmp_path: Path) -> None:
    # An update installs the files anew, and pip gives them the time of the
    # installation: newer than the copy a browser holds.
    www = tmp_path / "www"
    shutil.copytree(WWW_DIR, www)
    port = start_server(None, tmp_path, www_dir=www)
    stylesheet = www / "app.css"
    _, headers = status_and_headers(port, "GET", "/app.css")
    newer = stylesheet.stat().st_mtime + 10
    os.utime(stylesheet, (newer, newer))

    status, updated = status_and_headers(
        port, "GET", "/app.css", headers={"If-Modified-Since": headers["last-modified"]}
    )

    assert status == 200
    assert updated["last-modified"] != headers["last-modified"]


def test_video_is_not_kept(tmp_path: Path) -> None:
    port = start_server(FakeSource(), tmp_path)

    status, headers = status_and_headers(port, "GET", "/video")

    assert status == 200
    assert headers["cache-control"] == "no-cache"


def test_a_request_with_a_bad_version_is_answered_with_400(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    # The server refuses this before it has read a path from the request. Some
    # Python versions answer a request without a known version without a status
    # line and headers, so only the answer itself can be checked.
    with socket.create_connection(("localhost", port), timeout=5) as connection:
        connection.sendall(b"GET / FOO\r\n\r\n")
        with connection.makefile("rb") as stream:
            response = stream.read()

    assert b"400" in response
    assert request(port, "GET", "/")[0] == 200


def test_video_without_a_source_returns_503(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, _, body = request(port, "GET", "/video")

    assert status == 503
    assert b"unavailable" in body


def test_video_returns_503_when_the_source_fails(tmp_path: Path) -> None:
    port = start_server(BrokenSource(), tmp_path)

    status, _, _ = request(port, "GET", "/video")

    assert status == 503


def test_video_streams_mjpeg(tmp_path: Path) -> None:
    port = start_server(FakeSource(), tmp_path)

    status, content_type, body = request(port, "GET", "/video", amount=64)

    assert status == 200
    assert content_type == "multipart/x-mixed-replace; boundary=frame"
    assert body.startswith(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n")


def test_dispense_runs_the_servo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: calls.append((args, kwargs)))
    port = start_server(None, tmp_path)

    status, _, body = request(port, "POST", "/api/dispense")

    assert status == 200
    assert b"dispensed" in body
    # The default settings, as gpiozero takes them: pulse widths in seconds.
    assert calls == [((1.0, 2.0), {"pin": 18, "min_pulse_width": 0.001, "max_pulse_width": 0.002})]


def test_dispense_failure_returns_500(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("pwm is not enabled")

    monkeypatch.setattr(api.motor, "rotate", boom)
    port = start_server(None, tmp_path)

    status, _, body = request(port, "POST", "/api/dispense")

    assert status == 500
    assert b"dispense failed" in body


def test_a_dispense_that_worked_says_nothing_to_the_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    port = start_server(None, tmp_path)

    # htmx marks the requests of the page with this header. The button said
    # "Dispensing…" while it ran; an empty answer clears the message of an
    # earlier failure.
    status, content_type, body = request(
        port, "POST", "/api/dispense", headers={"HX-Request": "true"}
    )

    assert status == 200
    assert content_type.startswith("text/html")
    assert body == b""


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/version"),
        ("GET", "/api/settings"),
        ("GET", "/api/activity"),
        ("GET", "/api/system"),
        ("GET", "/api/log"),
        ("POST", "/api/dispense"),
    ],
)
def test_api_answers_are_never_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, method: str, path: str
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    port = start_server(None, tmp_path, journal=FakeJournal())

    status, headers = status_and_headers(port, method, path)

    assert status == 200
    # The version and the settings would otherwise come from an old copy.
    assert headers["cache-control"] == "no-store"


def test_failed_dispense_shows_the_reason_and_a_folded_log(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("<pwm> is not enabled")

    monkeypatch.setattr(api.motor, "rotate", boom)
    port = start_server(None, tmp_path)

    status, _, body = request(port, "POST", "/api/dispense", headers={"HX-Request": "true"})

    assert status == 500
    # The reason is the first line of the error text, escaped.
    assert body.startswith(b"Dispensing failed: &lt;pwm&gt; is not enabled<details>")
    assert b"<pwm>" not in body
    assert b"<summary>Show the log</summary><pre>" in body
    assert b"RuntimeError: &lt;pwm&gt; is not enabled\n</pre></details>" in body


def test_failed_dispense_without_a_reason_shows_only_the_short_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(api.motor, "rotate", boom)
    port = start_server(None, tmp_path)

    status, _, body = request(port, "POST", "/api/dispense", headers={"HX-Request": "true"})

    assert status == 500
    assert body.startswith(b"Dispensing failed<details>")


def test_failed_dispense_shows_only_the_first_line_of_the_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("pwm is not enabled\ncheck the cable")

    monkeypatch.setattr(api.motor, "rotate", boom)
    port = start_server(None, tmp_path)

    status, _, body = request(port, "POST", "/api/dispense", headers={"HX-Request": "true"})

    assert status == 500
    # The reason is the first line only; the rest of the text is in the log box.
    assert body.startswith(b"Dispensing failed: pwm is not enabled<details>")
    assert b"check the cable" not in body.split(b"<pre>")[0]
    assert body.endswith(b"RuntimeError: pwm is not enabled\ncheck the cable\n</pre></details>")


def test_failed_dispense_is_logged_with_its_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("pwm is not enabled")

    monkeypatch.setattr(api.motor, "rotate", boom)
    port = start_server(None, tmp_path)

    with structlog.testing.capture_logs() as logs:
        request(port, "POST", "/api/dispense", headers={"HX-Request": "true"})

    # The page shows only a short line, so the log is where the error lives.
    entry = next(entry for entry in logs if entry["event"] == "dispense failed")
    assert entry["error"] == "pwm is not enabled"
    assert entry["exc_info"]


def test_version_answers_json_to_a_program(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, content_type, body = request(port, "GET", "/api/version")

    assert status == 200
    assert content_type == "application/json"
    assert json.loads(body) == {"version": __version__}


def test_version_answers_the_number_to_the_page(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, content_type, body = request(
        port, "GET", "/api/version", headers={"HX-Request": "true"}
    )

    assert status == 200
    assert content_type.startswith("text/html")
    assert body == __version__.encode()


def test_serves_the_system_page(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, content_type, _ = request(port, "GET", "/system")

    assert (status, content_type.startswith("text/html")) == (200, True)


@pytest.mark.parametrize(
    ("journal", "log"),
    [(None, None), (FakeJournal(), "/api/log")],
    ids=["outside the service", "in the service"],
)
def test_a_program_gets_the_address_of_the_log_only_in_the_service(
    tmp_path: Path, journal: FakeJournal | None, log: str | None
) -> None:
    port = start_server(None, tmp_path, journal=journal)

    status, content_type, _ = request(port, "GET", "/api/system", headers=PAGE)
    answer = json.loads(request(port, "GET", "/api/system")[2])

    # The page gets the group either way; which level is chosen and how the
    # log is downloaded is what the browser tests see.
    assert (status, content_type.startswith("text/html")) == (200, True)
    assert answer == {"log": log}


def test_the_level_of_the_log_that_is_stored_holds_from_the_start(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    log_config.configure(level="warning", fmt="json")
    port = start_server(
        None, tmp_path, settings='{"camera_idle_timeout": 0.2, "log_level": "debug"}'
    )

    request(port, "GET", "/")

    # The server applies the stored level at its start: a request is logged,
    # which only the debug level does.
    assert "GET /" in capsys.readouterr().err


def test_a_level_of_the_log_that_is_saved_holds_at_once(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    log_config.configure(level="info", fmt="json")
    port = start_server(None, tmp_path)
    request(port, "GET", "/")
    assert "GET /" not in capsys.readouterr().err

    status, _, _ = request(
        port,
        "PUT",
        "/api/settings",
        body=b'{"log_level": "debug"}',
        headers={"Content-Type": "application/json"},
    )

    assert status == 200
    request(port, "GET", "/")
    assert "GET /" in capsys.readouterr().err


def test_the_log_is_downloaded(tmp_path: Path) -> None:
    port = start_server(None, tmp_path, journal=FakeJournal())

    assert request(port, "GET", "/api/log") == (200, "text/plain; charset=utf-8", b"The whole log")
    # The answer is a file named after the day of the download, in UTC as the
    # log is, and a browser never keeps it.
    _, headers = status_and_headers(port, "GET", "/api/log")
    day = f"{datetime.now(UTC):%Y-%m-%d}"
    assert headers["content-disposition"] == f'attachment; filename="leckerli-{day}.log"'
    assert headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("query", "log"),
    [
        ("", b"The whole log"),
        ("?days=", b"The whole log"),
        ("?days=1", b"The log since 1 days ago"),
        ("?days=7", b"The log since 7 days ago"),
        ("?days=30", b"The log since 30 days ago"),
        ("?days=9999", b"The log since 9999 days ago"),
    ],
    ids=["no days", "empty days", "a day", "a week", "a month", "the most"],
)
def test_the_log_of_the_last_days_is_downloaded(tmp_path: Path, query: str, log: bytes) -> None:
    port = start_server(None, tmp_path, journal=FakeJournal())

    assert request(port, "GET", f"/api/log{query}") == (200, "text/plain; charset=utf-8", log)


@pytest.mark.parametrize("days", ["0", "-1", "1.5", "week", "10000"])
def test_days_that_are_no_number_of_days_are_refused(tmp_path: Path, days: str) -> None:
    port = start_server(None, tmp_path, journal=FakeJournal())

    status, content_type, body = request(port, "GET", f"/api/log?days={days}")

    assert (status, content_type) == (400, "application/json")
    assert json.loads(body) == {
        "error": "invalid days",
        "detail": f"days must be a whole number from 1 to 9999, not '{days}'",
    }


def test_the_log_is_unavailable_outside_the_service(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, _, body = request(port, "GET", "/api/log")

    assert status == 503
    assert json.loads(body) == {
        "error": "log unavailable",
        "detail": "the log can be downloaded only while leckerli runs as a service",
    }


@pytest.mark.parametrize(
    "error",
    [OSError("journalctl is missing"), RuntimeError("No journal files were found")],
    ids=["missing", "failed"],
)
def test_a_log_that_cannot_be_read_answers_503(tmp_path: Path, error: Exception) -> None:
    port = start_server(None, tmp_path, journal=FakeJournal(error))

    with structlog.testing.capture_logs() as logs:
        status, _, body = request(port, "GET", "/api/log")

    assert status == 503
    assert json.loads(body) == {"error": "log unavailable", "detail": str(error)}
    # The log of the service says why, next to what the owner gets to read.
    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert [(entry["event"], entry["error"]) for entry in warnings] == [
        ("the log could not be read", str(error))
    ]


def test_a_client_that_hangs_up_prints_no_traceback(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    port = start_server(None, tmp_path)

    with structlog.testing.capture_logs() as logs:
        connection = socket.create_connection(("localhost", port))
        # A zero linger time resets the connection instead of closing it
        # politely, as a browser does with a connection it does not use.
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        connection.close()
        assert wait_until(lambda: any(entry["event"] == "client hung up" for entry in logs))

    # Python's server module prints a traceback for such an error by default.
    assert capsys.readouterr().err == ""
    status, _, _ = request(port, "GET", "/")
    assert status == 200


def test_unknown_post_returns_405(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, _, _ = request(port, "POST", "/nope")

    assert status == 405


def test_stalled_video_viewer_is_released(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A viewer that stops reading must not keep the camera on forever."""
    monkeypatch.setattr(api.Handler, "timeout", 0.2)
    port = start_server(FakeSource(interval=0), tmp_path)
    publisher = last_app().publisher
    assert publisher is not None

    stalled = socket.socket()
    stalled.connect(("localhost", port))
    stalled.sendall(b"GET /video HTTP/1.0\r\n\r\n")
    try:
        with structlog.testing.capture_logs() as logs:
            assert wait_until(lambda: publisher._subscribers == 1)

            # Nobody reads, so the server's socket buffers fill up, the write
            # times out and the viewer is released.
            assert wait_until(lambda: publisher._subscribers == 0, timeout=10)
    finally:
        stalled.close()

    # The log says how much the viewer got, and for how long it was sent.
    (left,) = [entry for entry in logs if entry["event"] == "video client disconnected"]
    assert left["frames"] >= 1
    assert left["seconds"] >= 0.2


def test_video_returns_503_when_the_source_is_exhausted(tmp_path: Path) -> None:
    port = start_server(FakeSource(count=0), tmp_path)

    status, _, body = request(port, "GET", "/video")

    assert status == 503
    assert b"unavailable" in body


def test_request_lines_are_logged_at_debug_level_only(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    port = start_server(None, tmp_path)

    # A request must not add a line to the normal log ...
    log_config.configure(level="info", fmt="json")
    request(port, "GET", "/")
    assert "GET /" not in capsys.readouterr().err

    # ... but it is still there for someone who asks for the debug level.
    log_config.configure(level="debug", fmt="json")
    request(port, "GET", "/")
    assert "GET /" in capsys.readouterr().err


def test_video_ignores_the_query_string(tmp_path: Path) -> None:
    # The page asks for a new address on every attempt: /video?t=<time>.
    port = start_server(FakeSource(), tmp_path)

    status, content_type, body = request(port, "GET", "/video?t=1", amount=64)

    assert status == 200
    assert content_type == "multipart/x-mixed-replace; boundary=frame"
    assert body.startswith(b"--frame")


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_an_unknown_path_answers_405(method: str, tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, _, _ = request(port, method, "/nope", body=b"")

    assert status == 405


def test_settings_answer_json_to_a_program(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, content_type, body = request(port, "GET", "/api/settings")

    assert status == 200
    assert content_type == "application/json"
    assert json.loads(body) == dataclasses.asdict(Settings(camera_idle_timeout=0.2))


def test_settings_answer_a_form_to_the_page(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, content_type, body = request(
        port, "GET", "/api/settings", headers={"HX-Request": "true"}
    )

    assert (status, content_type.startswith("text/html")) == (200, True)
    # One control per setting. The level of the log is not among them: the
    # System page sets it.
    shown = [name for names in SECTIONS.values() for name in names]
    assert body.count(b"<input ") + body.count(b"<select ") == len(shown)
    for name in shown:
        assert body.count(f'name="{name}"'.encode()) == 1
    assert b'name="log_level"' not in body


@pytest.mark.parametrize(
    ("source", "warned"),
    [(FakeJpegSource(), False), (None, True)],
    ids=["with a camera", "without a camera"],
)
def test_the_settings_page_warns_of_a_missing_camera(
    tmp_path: Path, source: FrameSource | None, warned: bool
) -> None:
    port = start_server(source, tmp_path)

    # When the page opens, and again after a save.
    for body in (
        request(port, "GET", "/api/settings", headers=PAGE)[2],
        request(port, "PUT", "/api/settings", body=b"jpeg_quality=80", headers=PAGE)[2],
    ):
        assert (b"<strong>No camera connected</strong>" in body) is warned


def test_a_program_changes_settings_with_json(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    port = start_server(None, tmp_path)

    status, content_type, body = request(
        port,
        "PUT",
        "/api/settings",
        body=b'{"dispense_duration": 3.5}',
        headers={"Content-Type": "application/json"},
    )

    assert status == 200
    assert content_type == "application/json"
    stored = json.loads(path.read_text())
    assert stored["dispense_duration"] == 3.5
    # The settings that were not sent stay as they were, and the answer is what
    # was stored.
    assert stored["jpeg_quality"] == 90
    assert json.loads(body) == stored


def test_the_page_changes_settings_with_a_form(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, content_type, _ = request(
        port,
        "PUT",
        "/api/settings",
        body=b"dispense_duration=3.5&jpeg_quality=95",
        headers=PAGE,
    )

    # The message and the fresh form are what the browser tests see.
    assert (status, content_type.startswith("text/html")) == (200, True)
    assert json.loads(request(port, "GET", "/api/settings")[2])["jpeg_quality"] == 95


def test_the_page_restores_the_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    path = tmp_path / "config.json"
    port = start_server(None, tmp_path)
    request(
        port,
        "PUT",
        "/api/settings",
        body=b"dispense_duration=3.5&jpeg_quality=95",
        headers={"HX-Request": "true"},
    )

    with structlog.testing.capture_logs() as logs:
        status, content_type, _ = request(port, "DELETE", "/api/settings", headers=PAGE)

    # The message and the fresh form are what the browser tests see.
    assert (status, content_type.startswith("text/html")) == (200, True)
    assert json.loads(path.read_text()) == dataclasses.asdict(Settings())
    saved = next(entry for entry in logs if entry["event"] == "settings saved")
    assert saved["changed"] == ["camera_idle_timeout", "dispense_duration", "jpeg_quality"]


def test_a_restore_at_the_defaults_changes_nothing(tmp_path: Path) -> None:
    port = start_server(None, tmp_path, settings="{}")

    # A program asks without the header of htmx and gets JSON.
    status, _, body = request(port, "DELETE", "/api/settings")

    assert status == 200
    assert json.loads(body) == dataclasses.asdict(Settings())


def test_another_website_may_not_change_the_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: calls.append(args))
    port = start_server(None, tmp_path)
    another_site = {"Origin": "http://evil.example", "HX-Request": "true"}

    assert request(port, "POST", "/api/dispense", headers=another_site)[0] == 403
    body = b"dispense_duration=9"
    assert request(port, "PUT", "/api/settings", body=body, headers=another_site)[0] == 403
    assert request(port, "DELETE", "/api/settings", headers=another_site)[0] == 403
    assert (
        request(port, "DELETE", "/api/recordings?id=20260101-000000-000000", headers=another_site)[
            0
        ]
        == 403
    )
    # A hidden frame sends "null" as its website.
    assert request(port, "POST", "/api/dispense", headers={"Origin": "null"})[0] == 403

    assert calls == []
    assert json.loads(request(port, "GET", "/api/settings")[2]) == dataclasses.asdict(
        Settings(camera_idle_timeout=0.2)
    )


def test_a_refused_request_with_a_large_body_still_gets_its_answer(tmp_path: Path) -> None:
    # The server must read the body before it closes the connection. A large
    # one does not arrive together with the headers, so without that the
    # connection is cut off and the client sees an error instead of the answer.
    port = start_server(None, tmp_path)

    status, _, body = request(
        port,
        "PUT",
        "/api/settings",
        body=b"x" * (64 * 1024),
        headers={"Origin": "http://evil.example"},
    )

    assert status == 403
    assert body == b""


def test_the_page_and_programs_may_change_the_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    port = start_server(None, tmp_path)
    page = {"Origin": f"http://localhost:{port}"}

    # The website of the page is the host of the request itself.
    assert request(port, "POST", "/api/dispense", headers=page)[0] == 200
    body = b"dispense_duration=3"
    assert request(port, "PUT", "/api/settings", body=body, headers=page)[0] == 200
    # A program such as curl sends no Origin header at all.
    assert request(port, "POST", "/api/dispense")[0] == 200


@pytest.mark.parametrize(
    ("body", "headers", "reason"),
    [
        (b"setting=" + b"1" * (64 * 1024), PAGE, "the body is too large"),
        # A form sends text; an empty input must reach the settings, which refuse it.
        (b"servo_pin=17.9", PAGE, "servo_pin must be a whole number, not '17.9'"),
        (b"jpeg_quality=101", PAGE, "jpeg_quality must be between 1 and 100, not 101"),
        (b"dispense_duration=", PAGE, "dispense_duration must be a number, not ''"),
        # A program may not send a name that is no setting.
        (b'{"treats": 3}', PROGRAM, "unknown setting 'treats'"),
        # What the page shows of a reason is text, even a reason with markup in it.
        (
            b'{"<b>treats</b>": 3}',
            {"HX-Request": "true", "Content-Type": "application/json"},
            "unknown setting '<b>treats</b>'",
        ),
        (b"[1]", PROGRAM, "the body must hold a JSON object"),
        # The level of the log is one of its five names.
        (
            b'{"log_level": "verbose"}',
            PROGRAM,
            "log_level must be one of critical, error, warning, info, debug, not 'verbose'",
        ),
    ],
    ids=[
        "too large",
        "decimal",
        "outside the limits",
        "empty",
        "unknown name",
        "a name with markup",
        "no object",
        "no level",
    ],
)
def test_a_change_that_is_not_allowed_is_refused_and_not_stored(
    tmp_path: Path, body: bytes, headers: dict[str, str], reason: str
) -> None:
    path = tmp_path / "config.json"
    port = start_server(None, tmp_path)

    status, _, answer = request(port, "PUT", "/api/settings", body=body, headers=headers)

    assert status == 400
    if "HX-Request" in headers:
        # The page gets the reason as text: it reads the same once decoded, and
        # nothing in it can be taken for markup.
        assert html.unescape(answer.decode()) == reason
        assert re.search(rb"<[a-zA-Z/]", answer) is None
    else:
        # A program gets the reason in JSON.
        assert json.loads(answer) == {"error": "invalid settings", "detail": reason}
    # The file is still what the test wrote before the server started.
    assert path.read_text() == '{"camera_idle_timeout": 0.2}'


def test_video_can_be_turned_off(tmp_path: Path) -> None:
    port = start_server(FakeSource(), tmp_path, settings='{"video_enabled": false}')

    status, _, body = request(port, "GET", "/video")

    assert status == 503
    assert b"video is turned off" in body


def test_turning_the_video_off_ends_a_running_stream(tmp_path: Path) -> None:
    port = start_server(FakeSource(interval=0), tmp_path)
    connection = socket.create_connection(("localhost", port), timeout=5)
    connection.sendall(b"GET /video HTTP/1.0\r\n\r\n")

    with structlog.testing.capture_logs() as logs:
        # The viewer gets pictures, then the owner turns the video off.
        received = b""
        while b"--frame" not in received:
            received += connection.recv(4096)
        request(port, "PUT", "/api/settings", body=b"video_enabled=off", headers=PAGE)

        # The server ends the stream instead of sending pictures nobody may see.
        while connection.recv(4096):
            pass

    connection.close()
    ended = next(entry for entry in logs if entry["event"] == "video stream ended")
    assert ended["error"] == "video is turned off"
    assert ended["frames"] >= 1
    # The server ended the stream; the viewer did not hang up.
    assert not any(entry["event"] == "video client disconnected" for entry in logs)


def test_a_recording_starts_while_the_live_video_is_off(tmp_path: Path) -> None:
    port = start_server(
        FakeJpegSource(),
        tmp_path,
        settings='{"video_enabled": false, "recording_manual_minutes": 0.1}',
    )

    assert request(port, "GET", "/video")[0] == 503
    assert request(port, "POST", "/api/recording")[0] == 200
    assert state(port)["recording"] == "manual"

    request(port, "DELETE", "/api/recording")
    assert wait_until(lambda: finished(tmp_path))


def test_the_camera_settings_reach_the_camera(tmp_path: Path) -> None:
    source = Picamera2Source(
        FakeCamera, encoder_factory=FAKE_ENCODER_FACTORY, output_factory=FAKE_OUTPUT_FACTORY
    )
    settings = (
        '{"jpeg_quality": 80, "video_width": "320", "video_fps": 2,'
        ' "recording_resolution": "1920x1080", "recording_fps": 15,'
        ' "recording_bitrate": 6}'
    )
    port = start_server(source, tmp_path, settings=settings)

    assert source.jpeg_quality == 80
    assert source.video_size == (320, 180)
    assert source.video_fps == 2
    assert source.recording_resolution == "1920x1080"
    assert source.recording_fps == 15
    assert source.recording_bitrate == 6_000_000

    request(
        port,
        "PUT",
        "/api/settings",
        body=b"video_width=960&video_fps=5&recording_fps=30&recording_bitrate=8",
        headers={"HX-Request": "true"},
    )

    assert source.video_size == (960, 540)
    assert source.video_fps == 5
    assert source.recording_fps == 30
    assert source.recording_bitrate == 8_000_000


@pytest.mark.parametrize(
    ("changes", "recorded", "live"),
    [
        ({"jpeg_quality": 80}, (1296, 972), (640, 480)),
        ({"video_width": "960"}, (1296, 972), (960, 720)),
        ({"video_fps": 10}, (1296, 972), (640, 480)),
        ({"recording_resolution": "1920x1080"}, (1920, 1080), (640, 360)),
        ({"recording_fps": 15}, (1296, 972), (640, 480)),
    ],
)
def test_a_changed_camera_setting_starts_the_camera_again_while_somebody_watches(
    tmp_path: Path, changes: dict[str, object], recorded: tuple[int, int], live: tuple[int, int]
) -> None:
    cameras: list[FakeCamera] = []

    def camera_factory() -> FakeCamera:
        cameras.append(FakeCamera())
        return cameras[-1]

    source = Picamera2Source(
        camera_factory, encoder_factory=FAKE_ENCODER_FACTORY, output_factory=FAKE_OUTPUT_FACTORY
    )
    port = start_server(source, tmp_path)

    # A viewer keeps the camera on, as a page does that is open in another tab.
    viewer = http.client.HTTPConnection("localhost", port, timeout=5)
    try:
        viewer.request("GET", "/video")
        response = viewer.getresponse()
        assert response.read(64).startswith(b"--frame")

        status, _, _ = request(
            port,
            "PUT",
            "/api/settings",
            body=json.dumps(changes).encode(),
            headers=PROGRAM,
        )
        assert status == 200

        # The camera that runs was set up with the old setting, so it is
        # released and a new one is set up with the new one.
        assert wait_until(lambda: len(cameras) == 2)
        assert cameras[0].closed
        assert cameras[1].started
        configured = cameras[1].configurations[0]
        assert (configured["main"]["size"], configured["lores"]["size"]) == (recorded, live)
    finally:
        viewer.close()


def test_settings_that_cannot_be_stored_answer_500(tmp_path: Path) -> None:
    # A folder in place of the file cannot be written to.
    path = tmp_path / "config.json"
    port = start_server(None, tmp_path)
    path.unlink()
    path.mkdir()

    status, _, body = request(
        port, "PUT", "/api/settings", body=b"dispense_duration=3.5", headers={"HX-Request": "true"}
    )

    assert status == 500
    assert body.startswith(b"Saving the settings failed: [Errno 21] Is a directory")
    assert b"<summary>Show the log</summary>" in body


def test_a_dispense_uses_the_saved_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: calls.append((args, kwargs)))
    port = start_server(None, tmp_path)
    request(
        port,
        "PUT",
        "/api/settings",
        body=b"dispense_speed=0.5&dispense_duration=3&servo_pin=17"
        b"&servo_min_pulse_ms=0.9&servo_max_pulse_ms=2.1",
        headers={"HX-Request": "true"},
    )

    request(port, "POST", "/api/dispense")

    assert calls[0][0] == (0.5, 3.0)
    assert calls[0][1] == {
        "pin": 17,
        "min_pulse_width": pytest.approx(0.0009),
        "max_pulse_width": pytest.approx(0.0021),
    }


def test_a_saved_idle_timeout_reaches_the_camera_switch(tmp_path: Path) -> None:
    port = start_server(FakeSource(), tmp_path)
    publisher = last_app().publisher
    assert publisher is not None
    assert publisher.idle_timeout == 0.2

    request(
        port,
        "PUT",
        "/api/settings",
        body=b"camera_idle_timeout=0.5",
        headers={"HX-Request": "true"},
    )

    assert publisher.idle_timeout == 0.5


# The recording of dispenses switched on, with a dispense and a clip that end
# quickly. The storage limit is given because its default is a share of the disk
# of the computer that runs the tests.
RECORDING = {
    "camera_idle_timeout": 0.2,
    "recording_limit_mb": 500,
    "recording_auto": True,
    "dispense_duration": 0.1,
    "recording_after": 0.1,
}


def clips(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "recordings").glob("*.mp4"))


def finished(tmp_path: Path) -> bool:
    """Tell whether a recording is complete; its details are written last."""
    return bool(list((tmp_path / "recordings").glob("*.json")))


def state(port: int) -> dict[str, Any]:
    return json.loads(request(port, "GET", "/api/recording")[2])


def test_the_page_switches_the_recording_of_dispenses_on_and_off(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    port = start_server(FakeJpegSource(), tmp_path)
    assert state(port)["automatic"] is False

    # A form leaves an unticked box out, so the page sends "off" itself.
    for form, expected in ((b"recording_auto=on", True), (b"recording_auto=off", False)):
        status, _, _ = request(
            port, "PUT", "/api/settings", body=form, headers={"HX-Request": "true"}
        )
        assert status == 200
        assert json.loads(path.read_text())["recording_auto"] is expected
        assert state(port)["automatic"] is expected

    # A program sends the boolean itself, and a saved length reaches the recorder.
    request(
        port,
        "PUT",
        "/api/settings",
        body=b'{"recording_auto": true, "recording_manual_minutes": 1}',
        headers={"Content-Type": "application/json"},
    )
    assert state(port) == {"recording": None, "remaining": 0.0, "manual": True, "automatic": True}


def test_the_answers_about_a_recording_are_html_for_the_page(tmp_path: Path) -> None:
    port = start_server(FakeJpegSource(), tmp_path)

    # What the label and the button show is what the browser tests see. Every
    # answer must render: none runs; a dispense from now on would be recorded;
    # a recording by hand runs; one is dispensed meanwhile; the recording ends.
    answers = [request(port, "GET", "/api/recording", headers=PAGE)]
    request(port, "PUT", "/api/settings", body=b"recording_auto=on", headers=PAGE)
    answers.append(request(port, "GET", "/api/recording", headers=PAGE))
    answers.append(request(port, "POST", "/api/recording", headers=PAGE))
    # Five minutes, less the moment that passed since it started.
    state_now = state(port)
    assert state_now["recording"] == "manual"
    assert 295 < state_now["remaining"] <= 300

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    try:
        answers.append(request(port, "POST", "/api/dispense", headers=PAGE))
    finally:
        monkeypatch.undo()

    answers.append(request(port, "DELETE", "/api/recording", headers=PAGE))

    for status, content_type, _ in answers:
        assert (status, content_type.startswith("text/html")) == (200, True)
    assert state(port)["recording"] is None
    # The recording by hand covered the dispense: one clip was written.
    assert wait_until(lambda: finished(tmp_path))
    assert len(clips(tmp_path)) == 1


def test_a_second_recording_by_hand_answers_409(tmp_path: Path) -> None:
    port = start_server(FakeJpegSource(), tmp_path)
    assert request(port, "POST", "/api/recording")[0] == 200

    status, _, body = request(port, "POST", "/api/recording")

    assert (status, json.loads(body)["error"]) == (409, "a recording is already running")
    request(port, "DELETE", "/api/recording")


@pytest.mark.parametrize(
    "source", [FakeJpegSource(), None], ids=["with a camera", "without a camera"]
)
def test_recordings_by_hand_are_refused_while_their_switch_is_off(
    tmp_path: Path, source: FrameSource | None
) -> None:
    # The switch comes before the camera: on a computer without a camera, the
    # recording is refused as turned off as well, not as impossible.
    port = start_server(
        source, tmp_path, settings='{"camera_idle_timeout": 0.2, "recording_manual": false}'
    )

    status, _, body = request(port, "POST", "/api/recording")

    assert (status, json.loads(body)["error"]) == (409, Reason.TURNED_OFF)
    assert state(port)["manual"] is False


def test_a_recording_by_hand_can_be_stopped_after_its_switch_is_turned_off(
    tmp_path: Path,
) -> None:
    port = start_server(FakeJpegSource(), tmp_path)
    assert request(port, "POST", "/api/recording", headers=PAGE)[0] == 200

    # Turned off while the recording runs, the recording can still be ended.
    assert (
        request(port, "PUT", "/api/settings", body=b"recording_manual=off", headers=PAGE)[0] == 200
    )

    assert request(port, "DELETE", "/api/recording", headers=PAGE)[0] == 200
    assert state(port)["recording"] is None


def test_a_dispense_that_is_not_recorded_by_its_switch_is_not_news_in_the_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    # The default settings: dispenses are not recorded.
    port = start_server(FakeJpegSource(), tmp_path)

    with structlog.testing.capture_logs() as logs:
        assert request(port, "POST", "/api/dispense")[0] == 200

    skipped = [entry for entry in logs if entry["event"] == "recording skipped"]
    # A switch that is off is a setting, not an event on every dispense.
    assert [(entry["log_level"], entry["reason"]) for entry in skipped] == [
        ("debug", Reason.TURNED_OFF)
    ]


def dispense_a_clip(port: int, tmp_path: Path) -> str:
    """Dispense with the recording of dispenses switched on, and name the clip."""
    assert request(port, "POST", "/api/dispense", headers=PAGE)[0] == 200
    assert wait_until(lambda: finished(tmp_path), timeout=5)
    (clip,) = clips(tmp_path)
    return clip.stem


def test_a_dispense_records_a_clip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    # The clip lasts about a second, long enough to look at its state while it
    # is written.
    port = start_server(
        FakeJpegSource(interval=0.01),
        tmp_path,
        settings=json.dumps({**RECORDING, "recording_after": 0.9}),
    )

    status, content_type, _ = request(port, "POST", "/api/dispense", headers=PAGE)

    # What the answer lets the page show is what the browser tests see.
    assert (status, content_type.startswith("text/html")) == (200, True)
    state_now = state(port)
    assert (state_now["recording"], state_now["manual"]) == ("dispense", False)
    assert state_now["automatic"] is True

    assert wait_until(lambda: finished(tmp_path), timeout=5)
    (clip,) = clips(tmp_path)
    identifier = clip.stem
    assert identifier.startswith(f"leckerli-{__version__}-")
    assert clip.with_suffix(".jpg").exists()
    assert clip.with_suffix(".json").exists()


def test_a_clip_is_listed_for_a_program(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    port = start_server(FakeJpegSource(), tmp_path, settings=json.dumps(RECORDING))
    identifier = dispense_a_clip(port, tmp_path)

    status, content_type, body = request(port, "GET", "/api/recordings")

    assert (status, content_type) == (200, "application/json")
    listing = json.loads(body)
    assert listing["notes"] == []
    assert listing["warnings"] == []
    assert listing["limit"] == 500_000_000
    (entry,) = listing["recordings"]
    assert entry["id"] == identifier
    assert entry["kind"] == "dispense"
    assert entry["size"] == FakeJpegSource.RECORD_BYTES
    assert entry["download"] == f"/api/recordings/file?id={identifier}"
    assert listing["used"] == entry["size"]
    # The dispense and the time after it, plus the moment the camera needed to start.
    assert 0.2 <= entry["seconds"] < 2


def test_the_preview_of_a_clip_is_the_first_picture_of_the_camera(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    port = start_server(FakeJpegSource(), tmp_path, settings=json.dumps(RECORDING))
    identifier = dispense_a_clip(port, tmp_path)

    # What the page shows for a clip is what the browser tests see.
    status, content_type, body = request(port, "GET", f"/api/recordings/poster?id={identifier}")

    assert (status, content_type) == (200, "image/jpeg")
    assert body == jpeg(1)


_VIDEO = bytes(range(256)) * 4
_VIDEO_URL = "/api/recordings/file?id=leckerli-0.1.0-20260101-000000-000000"


@pytest.mark.parametrize(
    ("byte_range", "status", "content_range", "expected"),
    [
        (None, 200, None, _VIDEO),
        ("bytes=0-9", 206, "bytes 0-9/1024", _VIDEO[:10]),
        ("bytes=1000-", 206, "bytes 1000-1023/1024", _VIDEO[1000:]),
        ("bytes=-5", 206, "bytes 1019-1023/1024", _VIDEO[-5:]),
        ("bytes=999999-", 416, None, b""),
    ],
    ids=["whole file", "from the start", "to the end", "the last bytes", "beyond the file"],
)
def test_the_video_is_sent_whole_or_as_the_part_a_player_asks_for(
    tmp_path: Path,
    byte_range: str | None,
    status: int,
    content_range: str | None,
    expected: bytes,
) -> None:
    port = start_server(None, tmp_path)
    # A video of known bytes, as a finished recording leaves it in the folder.
    # It is written after the start: what the server finds there at its start
    # it removes as unfinished.
    folder = tmp_path / "recordings"
    (folder / "leckerli-0.1.0-20260101-000000-000000.mp4").write_bytes(_VIDEO)

    connection = http.client.HTTPConnection("localhost", port, timeout=5)
    try:
        connection.request(
            "GET", _VIDEO_URL, headers={"Range": byte_range} if byte_range is not None else {}
        )
        response = connection.getresponse()
        body = response.read()
    finally:
        connection.close()

    assert (response.status, response.headers.get("Content-Range")) == (status, content_range)
    assert body == expected
    if byte_range is None:
        # What tells a video player that it may ask for parts.
        assert response.headers["Content-Type"] == "video/mp4"
        assert response.headers["Accept-Ranges"] == "bytes"


def test_a_recording_is_deleted_and_answers_the_list_that_is_left(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    port = start_server(FakeJpegSource(), tmp_path, settings=json.dumps(RECORDING))
    identifier = dispense_a_clip(port, tmp_path)

    status, content_type, _ = request(
        port, "DELETE", f"/api/recordings?id={identifier}", headers=PAGE
    )

    # The page gets the list that is left; what it shows is what the browser
    # tests see.
    assert (status, content_type.startswith("text/html")) == (200, True)
    assert list((tmp_path / "recordings").iterdir()) == []
    status, _, body = request(port, "DELETE", f"/api/recordings?id={identifier}")
    assert (status, json.loads(body)) == (404, {"error": "unknown recording"})


@pytest.mark.parametrize(
    "path",
    [
        "/api/recordings/file?id=../../etc/passwd",
        "/api/recordings/file?id=20260101-000000-000000",
        "/api/recordings/file",
        "/api/recordings/poster?id=drop",
        "/api/recordings/poster?id=",
        "/api/recordings/file?id=a&id=b",
    ],
)
def test_a_recording_that_is_no_recording_answers_404(path: str, tmp_path: Path) -> None:
    port = start_server(FakeJpegSource(), tmp_path)

    status, _, _ = request(port, "GET", path, amount=16)

    assert status == 404


def test_a_dispense_with_a_full_folder_is_answered_without_a_recording(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    port = start_server(
        FakeJpegSource(), tmp_path, settings=json.dumps({**RECORDING, "recording_limit_mb": 1})
    )
    # What an earlier run left without its details; the server leaves it be once it runs.
    (tmp_path / "recordings" / "leckerli-0.1.0-20260101-000000-000000.mp4").write_bytes(
        b"x" * 1_000_000
    )

    with structlog.testing.capture_logs() as logs:
        status, _, body = request(port, "POST", "/api/dispense", headers={"HX-Request": "true"})

    assert status == 200
    assert body == b""
    events = [entry["event"] for entry in logs]
    assert events.index("recording skipped") < events.index("dispensed a treat")
    assert len(clips(tmp_path)) == 1


def test_the_recordings_page_is_empty_by_default(tmp_path: Path) -> None:
    # The storage limit is given because its default is a share of the disk of
    # the computer that runs the tests.
    port = start_server(
        None, tmp_path, settings='{"camera_idle_timeout": 0.2, "recording_limit_mb": 500}'
    )

    status, content_type, _ = request(port, "GET", "/api/recordings", headers=PAGE)
    listing = json.loads(request(port, "GET", "/api/recordings")[2])

    # Nothing is noted or warned: that dispenses are not recorded by default
    # is a setting, which the settings page shows; a missing camera is said
    # there too, not here.
    assert (status, content_type.startswith("text/html")) == (200, True)
    assert (listing["recordings"], listing["notes"], listing["warnings"]) == ([], [], [])


def test_a_program_is_told_only_when_no_recording_is_allowed(tmp_path: Path) -> None:
    port = start_server(FakeJpegSource(), tmp_path)
    page = {"HX-Request": "true"}

    def save(form: bytes) -> None:
        request(port, "PUT", "/api/settings", body=form, headers=page)

    def listing() -> dict[str, Any]:
        return json.loads(request(port, "GET", "/api/recordings")[2])

    # Both kinds allowed, or one of them: nothing to say. A switch that is
    # turned off shows on the settings page.
    save(b"recording_auto=on")
    assert (listing()["notes"], listing()["warnings"]) == ([], [])
    save(b"recording_manual=off")
    assert (listing()["notes"], listing()["warnings"]) == ([], [])

    # Both off: nothing can be recorded, so a program is told in plain words.
    # The page shows the way to the settings instead.
    save(b"recording_auto=off")
    assert (listing()["notes"], listing()["warnings"]) == (["Recording is turned off."], [])


def test_a_program_is_warned_when_the_folder_is_full(tmp_path: Path) -> None:
    port = start_server(
        FakeJpegSource(), tmp_path, settings=json.dumps({**RECORDING, "recording_limit_mb": 1})
    )
    # A video without its details takes the room and is not listed.
    (tmp_path / "recordings" / "leckerli-0.1.0-20260101-000000-000000.mp4").write_bytes(
        b"x" * 1_000_000
    )

    listing = json.loads(request(port, "GET", "/api/recordings")[2])

    assert (listing["recordings"], listing["used"]) == ([], 0)
    assert listing["warnings"] == ["The folder is full: delete recordings to record new ones."]


def test_a_dispense_is_logged_for_the_activity_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    activity = Activity(tmp_path / "activity.jsonl", tz=UTC)
    port = start_server(None, tmp_path, activity=activity)

    request(port, "POST", "/api/dispense", headers=PAGE)
    request(port, "POST", "/api/dispense")

    # The page asked with the header of htmx, the program without.
    log = (tmp_path / "activity.jsonl").read_text().splitlines()
    assert [json.loads(line)["by"] for line in log] == ["page", "program"]
    status, content_type, body = request(port, "GET", "/api/activity")
    assert (status, content_type) == (200, "application/json")
    answer = json.loads(body)
    today = activity.today()
    assert answer["days"][today.isoformat()] == 2
    assert (answer["total"], answer["all_time"], answer["today"]) == (2, 2, 2)

    # A dispense that fails gave no treat, so the log does not count one.
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("pwm is not enabled")

    monkeypatch.setattr(api.motor, "rotate", boom)
    assert request(port, "POST", "/api/dispense")[0] == 500
    assert json.loads(request(port, "GET", "/api/activity")[2])["today"] == 2


def test_the_days_shown_depend_on_the_year_asked_for(tmp_path: Path) -> None:
    activity = Activity(tmp_path / "activity.jsonl", tz=UTC)
    port = start_server(None, tmp_path, activity=activity)
    today = activity.today()
    shown = {
        query: json.loads(request(port, "GET", f"/api/activity{query}")[2])["days"]
        for query in ("", "?year=2025", f"?year={today.year}")
    }

    def ends(days: dict[str, int]) -> tuple[str, str, int]:
        """Give the first day, the last day and how many days are shown."""
        keys = list(days)
        return keys[0], keys[-1], len(keys)

    # The last year, to the day: the day a year before today up to today.
    assert ends(shown[""]) == ((today - timedelta(days=365)).isoformat(), today.isoformat(), 366)
    # A year that is over shows every day of it; the current one ends today.
    assert ends(shown["?year=2025"]) == ("2025-01-01", "2025-12-31", 365)
    assert ends(shown[f"?year={today.year}"]) == (
        f"{today.year}-01-01",
        today.isoformat(),
        today.timetuple().tm_yday,
    )


def test_the_activity_page_answers_the_page_and_refuses_a_year_that_is_no_number(
    tmp_path: Path,
) -> None:
    activity = Activity(tmp_path / "activity.jsonl", tz=UTC)
    port = start_server(None, tmp_path, activity=activity)
    activity.record(DISPENSE, at=datetime(2025, 6, 1, 12, tzinfo=UTC))

    status, content_type, _ = request(port, "GET", "/api/activity?year=2025", headers=PAGE)

    # What the squares say, how they are coloured and grouped, and which years
    # can be chosen is what the browser tests and the tests of the view see.
    assert (status, content_type.startswith("text/html")) == (200, True)

    # A year that is no number of four digits is refused, with the reason.
    status, _, body = request(port, "GET", "/api/activity?year=abcd")
    assert status == 400
    assert json.loads(body) == {
        "error": "invalid year",
        "detail": "year must be a number of four digits, not 'abcd'",
    }
