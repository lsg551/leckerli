from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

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

    with pytest.raises(RuntimeError, match="camera unavailable"):
        next(frames)

    assert camera.closed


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


def test_the_stdin_source_cannot_record() -> None:
    source = StdinMjpegSource()

    assert source.can_record is False
    with pytest.raises(RuntimeError, match="StdinMjpegSource cannot record"):
        source.start_recording(Path("clip.mp4.part"))
