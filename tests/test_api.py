from __future__ import annotations

import dataclasses
import http.client
import json
import os
import re
import shutil
import socket
import struct
import threading
from collections.abc import Iterator
from http.server import HTTPServer
from pathlib import Path

import pytest
import structlog

import leckerli.server.api as api
from leckerli import __version__
from leckerli import logging as log_config
from leckerli.lib.camera import FrameSource, Picamera2Source
from leckerli.server.api import create_server
from leckerli.settings import SECTIONS, Settings, SettingsStore
from tests.helpers import BrokenSource, FakeCamera, FakeSource, wait_until

WWW_DIR = Path(api.__file__).resolve().parent.parent / "www"

_servers: list[HTTPServer] = []


@pytest.fixture(autouse=True)
def _stop_servers() -> Iterator[None]:
    yield
    while _servers:
        server = _servers.pop()
        server.shutdown()
        server.server_close()


def start_server(
    source: FrameSource | None,
    tmp_path: Path,
    settings: str = '{"camera_idle_timeout": 0.2}',
    *,
    www_dir: Path = WWW_DIR,
) -> int:
    """Start a server on an ephemeral loopback port.

    The server is shut down automatically when the test ends. Its settings are
    stored under `tmp_path`, so that no test touches the settings of the
    developer.

    Args:
        source: The frame source to stream, or None to leave `/video` unavailable.
        tmp_path: The folder of the test.
        settings: The contents of the config file before the server starts.
            A camera nobody watches switches off quickly, so no test waits
            for it.
        www_dir: The folder with the files of the pages.

    Returns:
        The port the server listens on.
    """
    config_file = tmp_path / "config.json"
    config_file.write_text(settings)
    server = create_server(
        "localhost",
        0,
        settings=SettingsStore(config_file),
        www_dir=www_dir,
        frame_source=source,
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _servers.append(server)

    return int(server.server_address[1])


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

    status, _, body = request(port, "GET", "/")

    assert status == 200
    assert b'id="stream"' in body


@pytest.mark.parametrize(
    "path", ["/", "/settings", "/app.css", "/vendor/htmx.min.js", "/favicon.svg"]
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
    # The server went on serving after that answer.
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


def test_dispense_answers_a_line_of_html_to_the_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    port = start_server(None, tmp_path)

    # htmx marks the requests of the page with this header.
    status, content_type, body = request(
        port, "POST", "/api/dispense", headers={"HX-Request": "true"}
    )

    assert status == 200
    assert content_type.startswith("text/html")
    assert body == b"Treat dispensed"


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/api/version"), ("GET", "/api/settings"), ("POST", "/api/dispense")],
)
def test_api_answers_are_never_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, method: str, path: str
) -> None:
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: None)
    port = start_server(None, tmp_path)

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
    # The folded box holds the traceback, which ends with the error.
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


def test_page_loads_its_version_from_the_server(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    _, _, page = request(port, "GET", "/")

    assert b'hx-get="/api/version"' in page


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
    # The server goes on working.
    status, _, _ = request(port, "GET", "/")
    assert status == 200


def test_page_loads_its_stylesheet_and_htmx(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    _, _, page = request(port, "GET", "/")

    for path in ("/app.css", "/vendor/htmx.min.js"):
        assert path.encode() in page
        status, _, _ = request(port, "GET", path)
        assert status == 200


def test_page_loads_its_icons(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    _, _, page = request(port, "GET", "/")

    for path, content_type in (
        ("/favicon.svg", "image/svg+xml"),
        ("/apple-touch-icon.png", "image/png"),
    ):
        assert path.encode() in page
        status, served_type, _ = request(port, "GET", path)
        assert status == 200
        assert served_type == content_type


def test_unknown_post_returns_405(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, _, _ = request(port, "POST", "/nope")

    assert status == 405


def test_stalled_video_viewer_is_released(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A viewer that stops reading must not keep the camera on forever."""
    monkeypatch.setattr(api.Handler, "timeout", 0.2)
    port = start_server(FakeSource(interval=0), tmp_path)
    publisher = api.Handler.publisher
    assert publisher is not None

    stalled = socket.socket()
    stalled.connect(("localhost", port))
    stalled.sendall(b"GET /video HTTP/1.0\r\n\r\n")
    try:
        assert wait_until(lambda: publisher._subscribers == 1)

        # Nobody reads, so the server's socket buffers fill up, the write
        # times out and the viewer is released.
        assert wait_until(lambda: publisher._subscribers == 0, timeout=10)
    finally:
        stalled.close()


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


def test_the_main_page_leads_to_the_settings_page(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, _, main_page = request(port, "GET", "/")
    assert status == 200
    assert b'href="/settings"' in main_page

    # The address has no file name. The page loads the settings from the server.
    status, _, settings_page = request(port, "GET", "/settings")
    assert status == 200
    assert b'hx-get="/api/settings"' in settings_page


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

    assert status == 200
    assert content_type.startswith("text/html")
    assert b'<form id="settings-form" hx-put="/api/settings" hx-target="#settings-message">' in body
    # One group per subject, and one input per setting between the limits that
    # the server checks. A whole number takes no decimals.
    groups = re.findall(rb"<legend>([^<]+)</legend>", body)
    assert [group.decode() for group in groups] == list(SECTIONS)
    assert body.count(b"<input ") == len(dataclasses.fields(Settings))
    assert (
        b'<input type="number" name="jpeg_quality" value="90" min="1" max="100" step="1">' in body
    )
    assert (
        b'<input type="number" name="dispense_duration" value="2" min="0.1" max="60" step="any">'
        in body
    )
    # Save is disabled until an input differs from the stored value; the script
    # on the page enables it.
    assert b"<button disabled>Save</button></form>" in body


def test_restore_defaults_is_disabled_while_the_defaults_are_set(tmp_path: Path) -> None:
    port = start_server(None, tmp_path, settings="{}")

    _, _, body = request(port, "GET", "/api/settings", headers={"HX-Request": "true"})

    # The button sends no values, because the server owns the defaults. htmx
    # asks before it sends.
    assert (
        b'<button id="restore-defaults" hx-delete="/api/settings" '
        b'hx-target="#settings-message" '
        b'hx-confirm="Restore the default settings? Your own values will be lost." '
        b"disabled>Restore defaults</button>" in body
    )
    assert b'<input type="hidden"' not in body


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

    status, _, body = request(
        port,
        "PUT",
        "/api/settings",
        body=b"dispense_duration=3.5&jpeg_quality=95",
        headers={"HX-Request": "true"},
    )

    assert status == 200
    # The message, then a fresh form. htmx puts it on the page in place of the
    # old one, so that the page shows what was stored.
    assert body.startswith(b'Settings saved<form id="settings-form" hx-swap-oob="true"')
    assert b'<input type="number" name="jpeg_quality" value="95"' in body
    assert b"<button disabled>Save</button></form>" in body
    # The restore button is enabled now: a value differs from the defaults.
    assert body.endswith(
        b'<button id="restore-defaults" hx-swap-oob="true" hx-delete="/api/settings" '
        b'hx-target="#settings-message" '
        b'hx-confirm="Restore the default settings? Your own values will be lost.">'
        b"Restore defaults</button>"
    )
    assert api.Handler.settings.current.jpeg_quality == 95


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

    # The button sends a request that carries no values.
    with structlog.testing.capture_logs() as logs:
        status, _, answer = request(port, "DELETE", "/api/settings", headers={"HX-Request": "true"})

    assert status == 200
    assert json.loads(path.read_text()) == dataclasses.asdict(Settings())
    # Only the values that differed from the defaults were changed.
    saved = next(entry for entry in logs if entry["event"] == "settings saved")
    assert saved["changed"] == ["camera_idle_timeout", "dispense_duration", "jpeg_quality"]
    # The fresh form shows the restored values, and the button is disabled again.
    assert answer.startswith(b"Settings saved")
    assert b'<input type="number" name="jpeg_quality" value="90"' in answer
    assert answer.endswith(b" disabled>Restore defaults</button>")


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
    # A hidden frame sends "null" as its website.
    assert request(port, "POST", "/api/dispense", headers={"Origin": "null"})[0] == 403

    # Nothing was dispensed and nothing was stored.
    assert calls == []
    assert api.Handler.settings.current == Settings(camera_idle_timeout=0.2)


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


def test_a_body_that_is_too_large_is_refused(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, _, body = request(
        port,
        "PUT",
        "/api/settings",
        body=b"setting=" + b"1" * (64 * 1024),
        headers={"HX-Request": "true"},
    )

    assert status == 400
    assert body == b"the body is too large"


def test_a_decimal_for_a_whole_number_setting_is_refused(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, _, body = request(
        port, "PUT", "/api/settings", body=b"servo_pin=17.9", headers={"HX-Request": "true"}
    )

    assert status == 400
    assert body == b"servo_pin must be a whole number, not &#x27;17.9&#x27;"


def test_the_picture_quality_reaches_the_camera(tmp_path: Path) -> None:
    source = Picamera2Source(FakeCamera)
    port = start_server(source, tmp_path, settings='{"jpeg_quality": 80}')

    assert source.jpeg_quality == 80

    request(port, "PUT", "/api/settings", body=b"jpeg_quality=70", headers={"HX-Request": "true"})

    assert source.jpeg_quality == 70


def test_invalid_settings_are_refused_and_not_stored(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    port = start_server(None, tmp_path)

    # A program may not send a name that is no setting.
    status, _, body = request(
        port,
        "PUT",
        "/api/settings",
        body=b'{"treats": 3}',
        headers={"Content-Type": "application/json"},
    )
    assert status == 400
    assert json.loads(body) == {"error": "invalid settings", "detail": "unknown setting 'treats'"}

    # The page gets the reason of a value outside its limits, or of no value.
    for form, reason in (
        (b"jpeg_quality=101", b"jpeg_quality must be between 1 and 100, not 101"),
        (b"dispense_duration=", b"dispense_duration must be a number, not &#x27;&#x27;"),
    ):
        status, _, body = request(
            port, "PUT", "/api/settings", body=form, headers={"HX-Request": "true"}
        )
        assert status == 400
        assert body == reason

    # The file is still what the test wrote before the server started.
    assert path.read_text() == '{"camera_idle_timeout": 0.2}'


def test_a_body_that_is_no_json_object_is_refused(tmp_path: Path) -> None:
    port = start_server(None, tmp_path)

    status, _, body = request(
        port,
        "PUT",
        "/api/settings",
        body=b"[1]",
        headers={"Content-Type": "application/json"},
    )

    assert status == 400
    assert json.loads(body)["detail"] == "the body must hold a JSON object"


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
    publisher = api.Handler.publisher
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
