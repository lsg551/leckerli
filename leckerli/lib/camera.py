"""Frame sources that yield individual JPEG frames.

`Picamera2Source` streams from a real Raspberry Pi camera. It only acquires the
camera while frames are being consumed and releases it again once iteration
stops, so an idle server does not hold (or strain) the camera.
"""

from __future__ import annotations

import abc
import io
import sys
from collections.abc import Callable, Generator
from typing import Any, Protocol, override


class Camera(Protocol):
    """The subset of the picamera2 API that `Picamera2Source` relies on."""

    options: dict[str, Any]

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def close(self) -> None: ...

    def capture_file(self, file: io.BytesIO, format: str) -> None: ...  # noqa: A002 - picamera2 API


class FrameSource(metaclass=abc.ABCMeta):
    """A source of JPEG frames."""

    @abc.abstractmethod
    def frames(self) -> Generator[bytes, None, None]:
        """Yield JPEG frames until the source ends or iteration is stopped."""
        raise NotImplementedError


class StdinMjpegSource(FrameSource):
    """Read a concatenated MJPEG stream from stdin and yield JPEG frames.

    Intended for debugging: pipe an external encoder into the server, e.g.

        rpicam-vid -t 0 --codec mjpeg --inline -o - | leckerli serve --camera-stdin

    An external pipe cannot be paused, so this source always reads from stdin
    (and relies on pipe backpressure when nobody is watching).
    """

    JPEG_START_OF_IMG = b"\xff\xd8"
    JPEG_END_OF_IMG = b"\xff\xd9"

    def __init__(self, *, chunk_size: int = 4096) -> None:
        self.chunk_size = chunk_size

    @override
    def frames(self) -> Generator[bytes, None, None]:
        buf = b""

        while True:
            chunk = sys.stdin.buffer.read(self.chunk_size)
            if not chunk:
                return

            buf += chunk
            extracted, buf = self._extract_frames(buf)
            yield from extracted

    @classmethod
    def _extract_frames(cls, buf: bytes) -> tuple[list[bytes], bytes]:
        frames: list[bytes] = []
        while True:
            start = buf.find(cls.JPEG_START_OF_IMG)
            end = buf.find(cls.JPEG_END_OF_IMG, start + 2)
            if start == -1 or end == -1:
                break
            frames.append(buf[start : end + 2])
            buf = buf[end + 2 :]
        return frames, buf


class Picamera2Source(FrameSource):
    """Stream JPEG frames from a Raspberry Pi camera.

    The camera is created lazily when iteration starts (using `camera_factory`)
    and closed again when iteration ends, so the device is only held while
    someone is actually watching.
    """

    def __init__(
        self,
        camera_factory: Callable[[], Camera],
        *,
        jpeg_quality: int = 90,
    ) -> None:
        self._camera_factory = camera_factory
        self.jpeg_quality = jpeg_quality

    def probe(self) -> None:
        camera = self._camera_factory()
        camera.close()

    @override
    def frames(self) -> Generator[bytes, None, None]:
        camera = self._camera_factory()
        previous_quality = camera.options.get("quality")
        camera.options["quality"] = self.jpeg_quality
        started = False

        try:
            camera.start()
            started = True

            while True:
                buffer = io.BytesIO()
                camera.capture_file(buffer, format="jpeg")
                yield buffer.getvalue()
        finally:
            if previous_quality is None:
                camera.options.pop("quality", None)
            else:
                camera.options["quality"] = previous_quality

            if started:
                camera.stop()
            camera.close()
