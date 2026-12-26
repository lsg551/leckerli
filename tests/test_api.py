from __future__ import annotations

import http.client
import socket
import threading
from collections.abc import Iterator
from http.server import HTTPServer
from pathlib import Path

import pytest

import leckerli.server.api as api
from leckerli import logging as log_config
from leckerli.lib.camera import FrameSource
from leckerli.server.api import create_server
from tests.helpers import BrokenSource, FakeSource, wait_until

WWW_DIR = Path(api.__file__).resolve().parent.parent / "www"

_servers: list[HTTPServer] = []


@pytest.fixture(autouse=True)
def _stop_servers() -> Iterator[None]:
    yield
    while _servers:
        server = _servers.pop()
        server.shutdown()
        server.server_close()


def start_server(source: FrameSource | None) -> int:
    """Start a server on an ephemeral loopback port.

    The server is shut down automatically when the test ends.

    Args:
        source: The frame source to stream, or None to leave `/video` unavailable.

    Returns:
        The port the server listens on.
    """
    server = create_server(
        "localhost",
        0,
        idle_timeout=0.2,
        www_dir=WWW_DIR,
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
) -> tuple[int, str, bytes]:
    connection = http.client.HTTPConnection("localhost", port, timeout=5)
    try:
        connection.request(method, path)
        response = connection.getresponse()
        content_type = response.headers.get("Content-Type", "")
        body = response.read(amount) if amount is not None else response.read()
        return response.status, content_type, body
    finally:
        connection.close()


def test_serves_the_index_page() -> None:
    port = start_server(None)

    status, _, body = request(port, "GET", "/")

    assert status == 200
    assert b'id="stream"' in body


def test_video_without_a_source_returns_503() -> None:
    port = start_server(None)

    status, _, body = request(port, "GET", "/video")

    assert status == 503
    assert b"unavailable" in body


def test_video_returns_503_when_the_source_fails() -> None:
    port = start_server(BrokenSource())

    status, _, _ = request(port, "GET", "/video")

    assert status == 503


def test_video_streams_mjpeg() -> None:
    port = start_server(FakeSource())

    status, content_type, body = request(port, "GET", "/video", amount=64)

    assert status == 200
    assert content_type == "multipart/x-mixed-replace; boundary=frame"
    assert body.startswith(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n")


def test_dispense_runs_the_servo(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(api.motor, "rotate", lambda *args, **kwargs: calls.append(args))
    port = start_server(None)

    status, _, body = request(port, "POST", "/api/dispense")

    assert status == 200
    assert b"dispensed" in body
    assert calls == [(api.DISPENSE_SPEED, api.DISPENSE_DURATION_SECONDS)]


def test_dispense_failure_returns_500(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("pwm is not enabled")

    monkeypatch.setattr(api.motor, "rotate", boom)
    port = start_server(None)

    status, _, body = request(port, "POST", "/api/dispense")

    assert status == 500
    assert b"dispense failed" in body


def test_unknown_post_returns_405() -> None:
    port = start_server(None)

    status, _, _ = request(port, "POST", "/nope")

    assert status == 405


def test_stalled_video_viewer_is_released(monkeypatch: pytest.MonkeyPatch) -> None:
    """A viewer that stops reading must not keep the camera on forever."""
    monkeypatch.setattr(api.Handler, "timeout", 0.2)
    port = start_server(FakeSource(interval=0))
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


def test_video_returns_503_when_the_source_is_exhausted() -> None:
    port = start_server(FakeSource(count=0))

    status, _, body = request(port, "GET", "/video")

    assert status == 503
    assert b"unavailable" in body


def test_request_lines_are_logged_at_debug_level_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    port = start_server(None)

    # A request must not add a line to the normal log ...
    log_config.configure(level="info", fmt="json")
    request(port, "GET", "/")
    assert "GET /" not in capsys.readouterr().err

    # ... but it is still there for someone who asks for the debug level.
    log_config.configure(level="debug", fmt="json")
    request(port, "GET", "/")
    assert "GET /" in capsys.readouterr().err
