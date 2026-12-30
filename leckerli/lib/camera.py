"""Abstraction for Raspberry Pi cameras to stream JPEG frames via the picamera2 API.

`Picamera2Source` streams from a real Raspberry Pi camera. It only acquires the
camera while frames are being consumed and releases it again once iteration
stops, so an idle server does not hold (or strain) the camera. While the camera
runs, the same source can also record: the hardware encoder of the camera
writes the pictures to a video file, and the live stream goes on.

`StdinMjpegSource` reads such a stream from stdin, for development; it records
through FFmpeg.
"""

from __future__ import annotations

import abc
import contextlib
import io
import shutil
import subprocess
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, Protocol, override

import structlog

log = structlog.get_logger(__name__)

# The pictures of the stream, and of a recording. The encoder of the Pi Zero 2 W
# takes at most 1920x1080 at 30 frames per second.
VIDEO_SIZE = (1296, 972)
# The top rate of a recording, in bits per second. A recording of a quiet scene
# takes less.
VIDEO_BITRATE = 3_000_000


class Camera(Protocol):
    """The subset of the picamera2 API that `Picamera2Source` relies on."""

    options: dict[str, Any]

    def create_video_configuration(self, *, main: dict[str, Any]) -> dict[str, Any]:
        """Describe how the camera delivers its pictures.

        Args:
            main: The size and the pixel format of the pictures.
        """

    def configure(self, config: dict[str, Any]) -> None:
        """Set up the camera with a configuration, before it starts.

        Args:
            config: What `create_video_configuration` gave.
        """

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

    # picamera2 ships no type information, so its objects are Any here.
    def start_encoder(self, encoder: Any, output: Any) -> None:  # noqa: ANN401
        """Start encoding the pictures of the running camera into `output`.

        Args:
            encoder: The encoder, e.g. picamera2's `H264Encoder`.
            output: Where the encoded video goes, e.g. picamera2's `PyavOutput`.
        """

    def stop_encoder(self, encoder: Any) -> None:  # noqa: ANN401
        """Stop an encoder and finish its output.

        Args:
            encoder: The encoder that `start_encoder` started.
        """


class FrameSource(metaclass=abc.ABCMeta):
    """A source of JPEG frames."""

    @property
    def can_record(self) -> bool:
        """Tell whether this source can record its pictures to a video file."""
        return False

    @abc.abstractmethod
    def frames(self) -> Generator[bytes, None, None]:
        """Yield JPEG frames until the source ends or iteration is stopped.

        Yields:
            The next JPEG frame.
        """
        raise NotImplementedError

    def start_recording(self, path: Path) -> None:
        """Start writing the pictures of the running source to a video file.

        Args:
            path: The video file to write.

        Raises:
            RuntimeError: Always, as this source cannot record.
        """
        raise RuntimeError(f"{type(self).__name__} cannot record into {path.name}")

    def stop_recording(self) -> None:
        """Stop the recording that `start_recording` started.

        Raises:
            RuntimeError: Always, as this source cannot record.
        """
        raise RuntimeError(f"{type(self).__name__} cannot record")


class StdinMjpegSource(FrameSource):
    """Read a concatenated MJPEG stream from stdin and yield JPEG frames.

    Intended for development: pipe a camera or a test pattern into the server, e.g.

        rpicam-vid -t 0 --codec mjpeg --inline -o - | leckerli serve --camera-stdin

    An external pipe cannot be paused, so this source always reads from stdin
    (and relies on pipe backpressure when nobody is watching). It records
    through FFmpeg: while a recording runs, every frame goes to FFmpeg as well,
    which writes the video file, as the hardware encoder of a camera does.
    FFmpeg starts with the recording, and the frames of that moment reach it in
    one burst, so the video is a little shorter than the recording's length
    says.
    """

    JPEG_START_OF_IMG = b"\xff\xd8"
    JPEG_END_OF_IMG = b"\xff\xd9"

    # What FFmpeg is told about the frames of a recording. They are timed by
    # their arrival and each one is kept with that time, so that a stream of
    # any frame rate keeps its frames and its length; FFmpeg would otherwise
    # fit them into a fixed rate and drop most of them. The format is named
    # because a recording is written to a name ending in ".mp4.part", which
    # says no format; the encoder of the camera needs the same (see
    # `cli._build_frame_source`).
    ENCODER_OPTIONS = (
        "-v",
        "error",
        "-use_wallclock_as_timestamps",
        "1",
        "-f",
        "mjpeg",
        "-i",
        "pipe:0",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-b:v",
        str(VIDEO_BITRATE),
        "-fps_mode",
        "passthrough",
        "-f",
        "mp4",
    )
    # How long FFmpeg may take to finish the video file once its input ended.
    ENCODER_CLOSE_SECONDS = 10.0

    def __init__(self, *, chunk_size: int = 4096) -> None:
        """Set up the source.

        Args:
            chunk_size: How many bytes to read from stdin at a time.
        """
        self.chunk_size = chunk_size
        self._ffmpeg = shutil.which("ffmpeg")
        # The encoder of the recording that runs. Only the thread of a
        # recording starts and stops it; the thread of the camera feeds it.
        self._encoder: subprocess.Popen[bytes] | None = None

    @property
    @override
    def can_record(self) -> bool:
        """Tell whether FFmpeg is installed, as it writes the recordings."""
        return self._ffmpeg is not None

    @override
    def start_recording(self, path: Path) -> None:
        """Start writing the frames of the stream to a video file through FFmpeg.

        The live stream goes on unchanged: FFmpeg is a process of its own.

        Args:
            path: The video file to write.

        Raises:
            RuntimeError: If FFmpeg is not installed.
            OSError: If FFmpeg cannot be started.
        """
        if self._ffmpeg is None:
            raise RuntimeError("ffmpeg is not installed, so nothing can be recorded")
        self._encoder = subprocess.Popen(
            [self._ffmpeg, *self.ENCODER_OPTIONS, str(path)], stdin=subprocess.PIPE
        )

    @override
    def stop_recording(self) -> None:
        """End the recording: FFmpeg finishes the video file.

        Raises:
            RuntimeError: If FFmpeg failed or did not finish in time.
        """
        encoder, self._encoder = self._encoder, None
        if encoder is None:
            return
        assert encoder.stdin is not None
        # The end of the input is the end of the video. FFmpeg may have failed
        # since the recording started: closing the pipe fails then, and the
        # status of FFmpeg says so below.
        with contextlib.suppress(OSError, ValueError):
            encoder.stdin.close()
        try:
            encoder.wait(timeout=self.ENCODER_CLOSE_SECONDS)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("ffmpeg did not finish the video file") from error
        if encoder.returncode != 0:
            raise RuntimeError(f"ffmpeg exited with status {encoder.returncode}")

    @override
    def frames(self) -> Generator[bytes, None, None]:
        buf = b""

        while True:
            chunk = sys.stdin.buffer.read(self.chunk_size)
            if not chunk:
                return

            buf += chunk
            extracted, buf = self._extract_frames(buf)
            for frame in extracted:
                self._encode(frame)
                yield frame

    def _encode(self, frame: bytes) -> None:
        """Give a frame to the encoder of the recording, if one runs.

        The encoder may have failed since the recording started, or the
        thread of the recording may be ending it right now. The recording
        notices both when it stops the encoder (`stop_recording`); the stream
        goes on.
        """
        encoder = self._encoder
        if encoder is None:
            return
        assert encoder.stdin is not None
        with contextlib.suppress(OSError, ValueError):
            encoder.stdin.write(frame)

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
    """Stream JPEG frames from a Raspberry Pi camera, and record it.

    The camera is created lazily when iteration starts (using `camera_factory`)
    and closed again when iteration ends, so the device is only held while
    someone is actually watching or recording. The camera is set up for video,
    so that the hardware encoder can record its pictures at any time.
    """

    def __init__(
        self,
        camera_factory: Callable[[], Camera],
        *,
        jpeg_quality: int = 90,
        encoder_factory: Callable[[], Any],
        output_factory: Callable[[Path], Any],
    ) -> None:
        """Set up the source.

        Args:
            camera_factory: Creates the camera. It is called again for every
                start, so the device is only held while frames are consumed.
            jpeg_quality: JPEG quality applied while this source is streaming.
                The camera's own setting is restored afterwards.
            encoder_factory: Creates the encoder of a recording, e.g.
                picamera2's `H264Encoder`. picamera2 stays out of this module,
                so that fakes can stand in.
            output_factory: Creates, for the path of a recording, where the
                encoder writes, e.g. picamera2's `PyavOutput`.
        """
        self._camera_factory = camera_factory
        self.jpeg_quality = jpeg_quality
        self._encoder_factory = encoder_factory
        self._output_factory = output_factory
        self._camera: Camera | None = None
        # The camera and the encoder of the recording that runs.
        self._recording: tuple[Camera, Any] | None = None

    @property
    @override
    def can_record(self) -> bool:
        """Tell that this source records through the encoder of the camera."""
        return True

    def probe(self) -> None:
        """Open the camera once to check that it is available, then release it.

        A camera that cannot be opened raises whatever the camera raises.
        """
        camera = self._camera_factory()
        camera.close()

    @override
    def start_recording(self, path: Path) -> None:
        """Start writing the pictures of the running camera to a video file.

        The encoder runs in the hardware of the camera, so the live stream
        goes on unchanged.

        Args:
            path: The video file to write.

        Raises:
            RuntimeError: If the camera is not running.
        """
        camera = self._camera
        if camera is None:
            raise RuntimeError("the camera is not running, so nothing can be recorded")
        encoder = self._encoder_factory()
        camera.start_encoder(encoder, self._output_factory(path))
        self._recording = (camera, encoder)

    @override
    def stop_recording(self) -> None:
        """Stop the encoder and finish the video file.

        The camera may have failed since the recording started. Its encoder
        still has to be stopped: that is what closes the video file.
        """
        recording, self._recording = self._recording, None
        if recording is None:
            return
        camera, encoder = recording
        camera.stop_encoder(encoder)

    @override
    def frames(self) -> Generator[bytes, None, None]:
        camera = self._camera_factory()
        previous_quality = camera.options.get("quality")
        camera.options["quality"] = self.jpeg_quality
        started = False
        self._camera = camera

        try:
            # A setup for video: the encoder needs the pictures as YUV420, and
            # the live stream takes its JPEG frames from the same pictures.
            camera.configure(
                camera.create_video_configuration(main={"size": VIDEO_SIZE, "format": "YUV420"})
            )
            camera.start()
            started = True
            log.info("camera started")

            while True:
                buffer = io.BytesIO()
                camera.capture_file(buffer, format="jpeg")
                yield buffer.getvalue()
        finally:
            self._camera = None
            if previous_quality is None:
                camera.options.pop("quality", None)
            else:
                camera.options["quality"] = previous_quality

            if started:
                camera.stop()
            camera.close()
            if started:
                log.info("camera stopped")
