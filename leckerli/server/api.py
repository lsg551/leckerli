"""HTTP API and static file server."""

from __future__ import annotations

import json
from collections.abc import Iterator
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from itertools import chain
from pathlib import Path
from typing import override
from urllib.parse import urlparse

import structlog

from ..lib import motor
from ..lib.camera import FrameSource
from .stream import StreamError, StreamPublisher

log = structlog.get_logger(__name__)

DISPENSE_SPEED = 1.0
DISPENSE_DURATION_SECONDS = 2.0

_FRAME_PREFIX = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
_FRAME_SUFFIX = b"\r\n"


class Handler(SimpleHTTPRequestHandler):
    publisher: StreamPublisher | None = None

    def _send_json(self, data: object, status: int = 200) -> None:
        payload = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _client(self) -> str:
        return f"{self.client_address[0]}:{self.client_address[1]}"

    @override
    def do_GET(self) -> None:
        if urlparse(self.path).path == "/video":
            self._stream_video()
            return
        super().do_GET()

    def do_POST(self) -> None:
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
            except StreamError as error:
                log.warning("video stream unavailable", error=str(error))
                self._send_json({"error": "video stream unavailable"}, status=503)
                return
            except StopIteration:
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
            except (BrokenPipeError, ConnectionResetError):
                log.info("video client disconnected", client=self._client())
            else:
                log.info("video client disconnected", client=self._client())

    def _dispense(self) -> None:
        try:
            motor.rotate(DISPENSE_SPEED, DISPENSE_DURATION_SECONDS)
        except Exception as error:
            log.error("dispense failed", error=str(error), exc_info=True)
            self._send_json(
                {"error": "dispense failed", "detail": str(error)},
                status=500,
            )
            return

        log.info("dispensed a treat")
        self._send_json({"status": "dispensed"})


def create_server(
    host: str,
    port: int,
    *,
    idle_timeout: float,
    cls: type[HTTPServer] = HTTPServer,
    www_dir: Path | None = None,
    frame_source: FrameSource | None = None,
) -> HTTPServer:
    if www_dir is not None and not www_dir.is_dir():
        raise ValueError("www_dir must be a directory")

    Handler.publisher = (
        StreamPublisher(frame_source, idle_timeout=idle_timeout)
        if frame_source is not None
        else None
    )

    handler = partial(Handler, directory=str(www_dir)) if www_dir else Handler
    return cls((host, port), handler)
