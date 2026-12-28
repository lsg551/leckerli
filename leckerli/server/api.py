"""HTTP API and static file server."""

from __future__ import annotations

import html
import json
import traceback
from collections.abc import Iterator
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from itertools import chain
from pathlib import Path
from typing import override
from urllib.parse import urlparse

import structlog

from .. import __version__
from ..lib import motor
from ..lib.camera import FrameSource
from .stream import StreamError, StreamPublisher

log = structlog.get_logger(__name__)

DISPENSE_SPEED = 1.0
DISPENSE_DURATION_SECONDS = 2.0
SOCKET_TIMEOUT_SECONDS = 15.0

_FRAME_PREFIX = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
_FRAME_SUFFIX = b"\r\n"


def _failed_dispense_html(error: Exception) -> str:
    """Build the HTML that tells the page about a failed dispense.

    The page shows the reason when the error has one, and offers the traceback
    in a folded box. The log gets the full error as well. The HTML carries no
    classes; the look of the box is set in styles/app.src.css.

    Args:
        error: The error that made dispensing fail.

    Returns:
        An HTML fragment for the page, with every text in it escaped.
    """
    line = "Dispensing failed"
    text = str(error).strip()
    if text:
        line += f": {html.escape(text.splitlines()[0])}"
    return (
        f"{line}<details><summary>Show the log</summary>"
        f"<pre>{html.escape(''.join(traceback.format_exception(error)))}</pre></details>"
    )


class Handler(SimpleHTTPRequestHandler):
    """Serve the video stream, the dispense API and the static web UI."""

    publisher: StreamPublisher | None = None
    # Ends a connection that stops taking data for this long. Without it a
    # viewer that stops reading (a phone leaving the Wi-Fi) keeps its thread
    # and its subscription alive, so the camera would never switch off.
    timeout = SOCKET_TIMEOUT_SECONDS

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, data: object, status: int = 200) -> None:
        self._send(json.dumps(data).encode("utf-8"), "application/json", status)

    def _send_html(self, fragment: str, status: int = 200) -> None:
        self._send(fragment.encode("utf-8"), "text/html; charset=utf-8", status)

    def _wants_html(self) -> bool:
        """Tell whether the client wants its answer as HTML for the page.

        The page sends its requests through htmx, which adds the `HX-Request`
        header. Other programs, such as Home Assistant, get JSON.

        Returns:
            True if the request has the header of htmx.
        """
        return "HX-Request" in self.headers

    @override
    def handle(self) -> None:
        """Handle the requests on one connection.

        A client that hangs up makes reading from or writing to the connection
        fail. That is normal: a browser closes connections that it opened but
        did not use, and a page that is closed while a dispense runs can no
        longer take its answer. It is logged, instead of being printed as a
        traceback by the server module.
        """
        try:
            super().handle()
        except ConnectionError as error:
            log.debug("client hung up", client=self._client(), error=str(error))

    def _client(self) -> str:
        return f"{self.client_address[0]}:{self.client_address[1]}"

    @override
    def log_message(self, format: str, *args: object) -> None:
        # The web server reports every request and every bad request. Left
        # alone, these lines go straight to stderr, past the log.
        line = f"{self.address_string()} - - [{self.log_date_time_string()}] {format % args}"
        log.debug(line)

    @override
    def do_GET(self) -> None:
        if urlparse(self.path).path == "/video":
            self._stream_video()
            return
        if urlparse(self.path).path == "/api/version":
            self._version()
            return
        super().do_GET()

    def do_POST(self) -> None:
        """Handle a POST request.

        `/api/dispense` dispenses a treat; any other path is answered with 405.
        """
        if urlparse(self.path).path == "/api/dispense":
            self._dispense()
            return

        self.send_response(405)
        self.end_headers()

    def _stream_video(self) -> None:
        publisher = self.publisher
        if publisher is None:
            self._send_json({"error": "video stream unavailable"}, status=503)
            return

        with publisher.subscribe() as frames:
            # Wait for the first frame before committing to a 200 response, so
            # that a camera that will not start is reported as 503 rather than
            # as an empty stream.
            iterator: Iterator[bytes] = iter(frames)
            try:
                first = next(iterator)
            except (StreamError, StopIteration) as error:
                log.warning("video stream unavailable", error=repr(error))
                self._send_json({"error": "video stream unavailable"}, status=503)
                return

            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            log.info("video client connected", client=self._client())
            try:
                for frame in chain((first,), iterator):
                    self.wfile.write(_FRAME_PREFIX + frame + _FRAME_SUFFIX)
            except StreamError as error:
                log.warning("video stream ended", error=str(error))
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                log.info("video client disconnected", client=self._client())
            else:
                log.info("video client disconnected", client=self._client())

    def _dispense(self) -> None:
        """Dispense a treat and answer the page with HTML to show, or JSON."""
        wants_html = self._wants_html()
        try:
            motor.rotate(DISPENSE_SPEED, DISPENSE_DURATION_SECONDS)
        except Exception as error:
            log.error("dispense failed", error=str(error), exc_info=True)
            if wants_html:
                self._send_html(_failed_dispense_html(error), status=500)
            else:
                self._send_json(
                    {"error": "dispense failed", "detail": str(error)},
                    status=500,
                )
            return

        log.info("dispensed a treat")
        if wants_html:
            self._send_html("Treat dispensed")
        else:
            self._send_json({"status": "dispensed"})

    def _version(self) -> None:
        """Answer the version of the installed package: text for the page, JSON otherwise."""
        if self._wants_html():
            self._send_html(html.escape(__version__))
        else:
            self._send_json({"version": __version__})


def create_server(
    host: str,
    port: int,
    *,
    idle_timeout: float,
    cls: type[HTTPServer] = HTTPServer,
    www_dir: Path,
    frame_source: FrameSource | None = None,
) -> HTTPServer:
    """Create the HTTP server, wired up with its frame source.

    Args:
        host: Address the server binds to.
        port: Port the server binds to.
        idle_timeout: Seconds to keep the camera running after the last viewer
            leaves.
        cls: The server class to instantiate, e.g. `ThreadingHTTPServer`.
        www_dir: Directory with the static files.
        frame_source: Source of the video stream. Without one, `/video` answers
            503.

    Returns:
        The server, not yet serving.
    """
    if not www_dir.is_dir():
        raise ValueError("www_dir must be a directory")

    Handler.publisher = (
        StreamPublisher(frame_source, idle_timeout=idle_timeout)
        if frame_source is not None
        else None
    )

    handler = partial(Handler, directory=str(www_dir))
    return cls((host, port), handler)
