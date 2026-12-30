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
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, Protocol, override

import structlog

log = structlog.get_logger(__name__)

# The pictures of a recording, and of the live stream, are settings. The
# encoder of the Pi Zero 2 W takes at most 1920x1080 at 30 frames per second.
# The live stream is smaller: every frame is encoded in software and sent over
# the Wi-Fi of the Pi. These are the values a new device starts with.
VIDEO_BITRATE = 4_000_000
VIDEO_FPS = 30
VIDEO_LIVE_FPS = 5


def _size(value: str) -> tuple[int, int]:
    """Give the size that a resolution setting names, such as "640x480"."""
    width, height = value.split("x")
    return int(width), int(height)


def _mode_text(mode: dict[str, Any]) -> str:
    """Describe a sensor mode for the log."""
    if "size" not in mode:
        return str(mode.get("format", "unknown"))
    width, height = mode["size"]
    fps = mode.get("fps")
    return f"{width}x{height}@{fps:g}" if fps is not None else f"{width}x{height}"


class Camera(Protocol):
    """The subset of the picamera2 API that `Picamera2Source` relies on."""

    options: dict[str, Any]

    @property
    def camera_properties(self) -> dict[str, Any]:
        """What the camera says about itself, such as its model."""

    @property
    def sensor_modes(self) -> list[dict[str, Any]]:
        """The native sensor modes, with their sizes and frame rates."""

    def create_video_configuration(
        self,
        *,
        main: dict[str, Any],
        lores: dict[str, Any] | None = None,
        controls: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Describe how the camera delivers its pictures.

        Args:
            main: The size and the pixel format of the pictures of a recording.
            lores: The size and the pixel format of the smaller pictures of the
                live stream, or None when the camera delivers only main.
            controls: What the camera is told while it runs, such as how long
                a frame may take.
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

    def capture_file(
        self,
        file: io.BytesIO,
        format: str,  # noqa: A002 - picamera2 API
        name: str = "main",
    ) -> None:
        """Write a single captured frame to a buffer.

        Args:
            file: The buffer that receives the image.
            format: The image format, e.g. "jpeg".
            name: The stream the picture comes from, "main" or "lores".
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
    @staticmethod
    def encoder_options(bitrate: int) -> list[str]:
        """Give the arguments for FFmpeg, with the bitrate of the recording.

        Args:
            bitrate: The top rate of the recording, in bits per second.

        Returns:
            The arguments that go before the name of the video file.
        """
        return [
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
            str(bitrate),
            "-fps_mode",
            "passthrough",
            "-f",
            "mp4",
        ]

    # How long FFmpeg may take to finish the video file once its input ended.
    ENCODER_CLOSE_SECONDS = 10.0

    def __init__(self, *, chunk_size: int = 4096) -> None:
        """Set up the source.

        Args:
            chunk_size: How many bytes to read from stdin at a time.
        """
        self.chunk_size = chunk_size
        self._ffmpeg = shutil.which("ffmpeg")
        # The top rate of a recording, in bits per second. The server sets it
        # from the settings.
        self.recording_bitrate = VIDEO_BITRATE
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
            [self._ffmpeg, *self.encoder_options(self.recording_bitrate), str(path)],
            stdin=subprocess.PIPE,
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
        video_size: tuple[int, int] = (640, 480),
        video_fps: int = VIDEO_LIVE_FPS,
        recording_resolution: str = "1296x972",
        recording_fps: int = VIDEO_FPS,
        recording_bitrate: int = VIDEO_BITRATE,
        encoder_factory: Callable[[int, int], Any],
        output_factory: Callable[[Path], Any],
        clock: Callable[[], float] = time.monotonic,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        """Set up the source.

        Args:
            camera_factory: Creates the camera. It is called again for every
                start, so the device is only held while frames are consumed.
            jpeg_quality: JPEG quality applied while this source is streaming.
            video_size: The size of the live pictures, such as (640, 480).
            video_fps: How many live pictures per second are captured.
            recording_resolution: The size of a recording, such as "1296x972".
            recording_fps: How many pictures per second the camera produces.
            recording_bitrate: The top rate of a recording, in bits per second.
            encoder_factory: Creates the encoder of a recording, e.g.
                picamera2's `H264Encoder`, for a bitrate and a frame rate.
                picamera2 stays out of this module, so that fakes can stand in.
            output_factory: Creates, for the path of a recording, where the
                encoder writes, e.g. picamera2's `PyavOutput`.
            clock: Gives the time in seconds that paces the live pictures.
                A test passes its own clock, so that it changes nothing for
                the other threads of the program.
            pause: Waits the given seconds before the next live picture.
                A test passes its own.
        """
        self._camera_factory = camera_factory
        self.jpeg_quality = jpeg_quality
        self.video_size = video_size
        self.video_fps = video_fps
        self.recording_resolution = recording_resolution
        self.recording_fps = recording_fps
        self.recording_bitrate = recording_bitrate
        self._encoder_factory = encoder_factory
        self._output_factory = output_factory
        self._clock = clock
        self._pause = pause
        self._camera: Camera | None = None
        # The camera and the encoder of the recording that runs.
        self._recording: tuple[Camera, Any] | None = None
        # What the last probe learned about the camera; empty when it could
        # not be read.
        self.model: str | None = None
        self.sensor_modes: list[dict[str, Any]] = []

    @property
    @override
    def can_record(self) -> bool:
        """Tell that this source records through the encoder of the camera."""
        return True

    def probe(self) -> None:
        """Open the camera once to check that it is available and to read what it can do.

        The model and the sensor modes of the camera are logged and kept. A
        camera that cannot be opened raises whatever the camera raises. When
        the model or the modes cannot be read, the camera still counts as
        available: they are only information for the log and for later use.
        """
        camera = self._camera_factory()
        try:
            self._read_capabilities(camera)
        finally:
            camera.close()

    def _read_capabilities(self, camera: Camera) -> None:
        """Read the model and the sensor modes of an open camera.

        Args:
            camera: The open camera.
        """
        try:
            model = str(camera.camera_properties.get("Model", "unknown"))
            modes = camera.sensor_modes
        except Exception as error:  # noqa: BLE001 - information only, never a failure
            log.warning("camera capabilities unavailable", error=str(error))
            return
        self.model = model
        self.sensor_modes = modes
        log.info(
            "camera detected",
            model=model,
            modes=[_mode_text(mode) for mode in modes],
        )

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
        encoder = self._encoder_factory(self.recording_bitrate, self.recording_fps)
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
        camera.options["quality"] = self.jpeg_quality
        started = False
        self._camera = camera

        try:
            # Two streams: the encoder of a recording takes `main`, and the live
            # stream takes its JPEG frames from the smaller `lores`. The camera
            # produces pictures at the frame rate of a recording; the live
            # stream captures fewer of them below.
            frame_us = 1_000_000 // self.recording_fps
            camera.configure(
                camera.create_video_configuration(
                    main={"size": _size(self.recording_resolution), "format": "YUV420"},
                    lores={"size": self.video_size, "format": "YUV420"},
                    controls={"FrameDurationLimits": (frame_us, frame_us)},
                )
            )
            camera.start()
            started = True
            log.info("camera started")

            # The live stream shows fewer frames than the camera produces. A
            # deadline keeps the rate steady without catching up after a slow
            # frame; the first picture comes at once.
            interval = 1 / self.video_fps
            deadline = self._clock()
            while True:
                buffer = io.BytesIO()
                camera.capture_file(buffer, format="jpeg", name="lores")
                yield buffer.getvalue()
                deadline += interval
                pause = deadline - self._clock()
                if pause > 0:
                    self._pause(pause)
                else:
                    deadline = self._clock()
        finally:
            self._camera = None

            if started:
                camera.stop()
            camera.close()
            if started:
                log.info("camera stopped")
