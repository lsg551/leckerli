from __future__ import annotations

import io
import itertools
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import structlog

from leckerli.lib import camera
from leckerli.lib.camera import Picamera2Source, StdinMjpegSource
from tests.helpers import FAKE_ENCODER_FACTORY, FAKE_OUTPUT_FACTORY, FakeCamera


def test_extract_frames_splits_multiple_frames() -> None:
    data = b"\xff\xd8one\xff\xd9\xff\xd8two\xff\xd9"

    frames, remainder = StdinMjpegSource._extract_frames(data)

    assert frames == [b"\xff\xd8one\xff\xd9", b"\xff\xd8two\xff\xd9"]
    assert remainder == b""


def test_extract_frames_keeps_incomplete_frame() -> None:
    frames, remainder = StdinMjpegSource._extract_frames(b"\xff\xd8partial")

    assert frames == []
    assert remainder == b"\xff\xd8partial"


def test_stdin_source_reads_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    stdin = io.BytesIO(b"\xff\xd8one\xff\xd9\xff\xd8two\xff\xd9")

    class FakeStdin:
        buffer = stdin

    monkeypatch.setattr(sys, "stdin", FakeStdin())

    assert list(StdinMjpegSource().frames()) == [b"\xff\xd8one\xff\xd9", b"\xff\xd8two\xff\xd9"]


def source_for(camera: FakeCamera, jpeg_quality: int = 90) -> Picamera2Source:
    """A source over `camera`, with stand-ins for picamera2's encoder and output."""
    return Picamera2Source(
        lambda: camera,
        jpeg_quality=jpeg_quality,
        encoder_factory=FAKE_ENCODER_FACTORY,
        output_factory=FAKE_OUTPUT_FACTORY,
    )


def test_picamera2_source_sets_the_camera_up_for_video_and_releases_it() -> None:
    camera = FakeCamera()
    source = source_for(camera, jpeg_quality=80)
    assert source.can_record

    with structlog.testing.capture_logs() as logs:
        frames = source.frames()
        assert next(frames) == b"JPEG"
        assert camera.started
        assert camera.options["quality"] == 80
        # The encoder of a recording needs the pictures as YUV420; the live stream
        # takes its JPEG frames from the same pictures.
        assert camera.configurations == [{"main": {"size": (1296, 972), "format": "YUV420"}}]

        frames.close()

    assert not camera.started
    assert camera.closed
    assert "quality" not in camera.options
    # The log says that the camera ran, and that it was closed afterwards.
    assert [entry["event"] for entry in logs] == ["camera started", "camera stopped"]


def test_picamera2_source_restores_previous_quality() -> None:
    camera = FakeCamera()
    camera.options["quality"] = 55

    frames = source_for(camera).frames()
    next(frames)
    frames.close()

    assert camera.options["quality"] == 55


def test_picamera2_source_releases_camera_when_start_fails() -> None:
    camera = FakeCamera(fail_on_start=True)
    frames = source_for(camera).frames()

    with (
        structlog.testing.capture_logs() as logs,
        pytest.raises(RuntimeError, match="camera unavailable"),
    ):
        next(frames)

    assert camera.closed
    # A camera that never started is not said to have stopped.
    assert [entry["event"] for entry in logs] == []


def test_a_recording_runs_the_encoder_of_the_running_camera() -> None:
    camera = FakeCamera()
    outputs: list[Path] = []
    source = Picamera2Source(
        lambda: camera, encoder_factory=FAKE_ENCODER_FACTORY, output_factory=outputs.append
    )
    clip = Path("clip.mp4.part")

    # Nobody watches, so the camera is off and nothing can be recorded.
    with pytest.raises(RuntimeError, match="the camera is not running"):
        source.start_recording(clip)

    frames = source.frames()
    next(frames)
    source.start_recording(clip)

    assert len(camera.encoders) == 1
    assert outputs == [clip]

    source.stop_recording()
    assert camera.stopped_encoders == camera.encoders

    # Stopping twice, or after the camera stopped, is harmless.
    source.stop_recording()
    frames.close()
    source.stop_recording()
    assert camera.stopped_encoders == camera.encoders


def test_the_encoder_is_stopped_after_the_camera_is_gone() -> None:
    camera = FakeCamera()
    source = Picamera2Source(
        lambda: camera, encoder_factory=FAKE_ENCODER_FACTORY, output_factory=FAKE_OUTPUT_FACTORY
    )
    frames = source.frames()
    next(frames)
    source.start_recording(Path("clip.mp4.part"))

    # The camera fails while it records: the stream ends and the camera is closed.
    frames.close()

    # Stopping the encoder then is what closes the video file; it must not fail.
    source.stop_recording()

    assert camera.stopped_encoders == camera.encoders


def test_probe_creates_and_closes_the_camera() -> None:
    camera = FakeCamera()

    source_for(camera).probe()

    assert camera.closed


class FakeProcess:
    """Stands in for the FFmpeg process of a recording.

    `outcome` is what `wait` ends with: the status of FFmpeg, or the error it
    raises.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        self.args = args
        self.kwargs = kwargs
        self.stdin = io.BytesIO()
        self.waited = False
        self.returncode: int | None = None
        self.outcome: int | Exception = 0

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        if isinstance(self.outcome, Exception):
            raise self.outcome
        self.returncode = self.outcome
        return self.outcome


@pytest.fixture
def ffmpeg(monkeypatch: pytest.MonkeyPatch) -> list[FakeProcess]:
    """FFmpeg as far as the stdin source is concerned.

    It is found on the PATH, and the process of a recording is a stand-in
    that collects what goes to FFmpeg. The tests need no FFmpeg.

    Returns:
        The processes that were started, in order.
    """
    processes: list[FakeProcess] = []

    def popen(*args: object, **kwargs: object) -> FakeProcess:
        processes.append(FakeProcess(*args, **kwargs))
        return processes[-1]

    monkeypatch.setattr(camera.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(camera.subprocess, "Popen", popen)
    return processes


FRAME = b"\xff\xd8one\xff\xd9"


@pytest.fixture
def stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stdin that holds three frames."""
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(FRAME * 3)))


def test_the_stdin_source_records_through_ffmpeg(ffmpeg: list[FakeProcess], stream: None) -> None:
    source = StdinMjpegSource()
    assert source.can_record
    clip = Path("clip.mp4.part")

    frames = source.frames()
    # Before the recording nothing goes to FFmpeg.
    next(frames)
    source.start_recording(clip)
    assert list(frames) == [FRAME, FRAME]
    (process,) = ffmpeg
    # The frames since the recording started went to FFmpeg ...
    assert process.stdin.getvalue() == FRAME * 2
    source.stop_recording()
    # Stopping again is harmless.
    source.stop_recording()
    # ... and the end of its input is what ends the video.
    assert process.stdin.closed
    assert process.waited

    options = StdinMjpegSource.ENCODER_OPTIONS
    assert process.args == (["/usr/bin/ffmpeg", *options, str(clip)],)
    assert process.kwargs == {"stdin": subprocess.PIPE}
    # The name of the file says no format, the frames are timed by their
    # arrival, and every frame keeps its time: the video holds the stream.
    assert options[-2:] == ("-f", "mp4")
    assert ("-use_wallclock_as_timestamps", "1") in itertools.pairwise(options)
    assert ("-fps_mode", "passthrough") in itertools.pairwise(options)


def test_the_stdin_source_cannot_record_without_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(camera.shutil, "which", lambda name: None)
    source = StdinMjpegSource()

    assert not source.can_record
    with pytest.raises(RuntimeError, match="ffmpeg is not installed"):
        source.start_recording(Path("clip.mp4.part"))


@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        (1, "ffmpeg exited with status 1"),
        (subprocess.TimeoutExpired("ffmpeg", 10.0), "ffmpeg did not finish the video file"),
    ],
    ids=["ffmpeg failed", "ffmpeg did not finish"],
)
def test_a_recording_fails_when_ffmpeg_does(
    ffmpeg: list[FakeProcess], stream: None, outcome: int | Exception, message: str
) -> None:
    source = StdinMjpegSource()
    frames = source.frames()
    next(frames)
    source.start_recording(Path("clip.mp4.part"))

    # The recording says that it failed, as one through the camera does, and
    # the stream goes on.
    ffmpeg[0].outcome = outcome
    with pytest.raises(RuntimeError, match=message):
        source.stop_recording()
    assert next(frames) == FRAME


def test_the_stream_goes_on_when_ffmpeg_has_ended(ffmpeg: list[FakeProcess], stream: None) -> None:
    source = StdinMjpegSource()
    frames = source.frames()
    next(frames)
    source.start_recording(Path("clip.mp4.part"))

    # FFmpeg is gone: writes to it fail, as to a broken pipe.
    ffmpeg[0].stdin.close()
    assert list(frames) == [FRAME, FRAME]

    # The recording says that it failed when it ends.
    ffmpeg[0].outcome = 1
    with pytest.raises(RuntimeError, match="status 1"):
        source.stop_recording()
