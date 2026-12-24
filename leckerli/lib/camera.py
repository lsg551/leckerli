"""Abstraction for Raspberry Pi cameras to stream JPEG frames via the picamera2 API.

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

    def start(self) -> None:
        """Start the camera."""

    def stop(self) -> None:
        """Stop the camera."""

    def close(self) -> None:
        """Release the camera device."""

    def capture_file(self, file: io.BytesIO, format: str) -> None:  # noqa: A002 - picamera2 API
        """Write a single captured frame to a buffer.

        Args:
            file: The buffer that receives the image.
            format: The image format, e.g. "jpeg".
        """


class FrameSource(metaclass=abc.ABCMeta):
    """A source of JPEG frames."""

    @abc.abstractmethod
    def frames(self) -> Generator[bytes, None, None]:
        """Yield JPEG frames until the source ends or iteration is stopped.

        Yields:
            The next JPEG frame.
        """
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
        """Set up the source.

        Args:
            chunk_size: How many bytes to read from stdin at a time.
        """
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
        """Set up the source.

        Args:
            camera_factory: Creates the camera. It is called again for every
                start, so the device is only held while frames are consumed.
            jpeg_quality: JPEG quality applied while this source is streaming.
                The camera's own setting is restored afterwards.
        """
        self._camera_factory = camera_factory
        self.jpeg_quality = jpeg_quality

    def probe(self) -> None:
        """Open the camera once to check that it is available, then release it.

        A camera that cannot be opened raises whatever the camera raises.
        """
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
