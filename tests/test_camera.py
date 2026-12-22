"""Tests for the frame sources."""

from __future__ import annotations

import io
import sys

import pytest

from leckerli.lib.camera import Picamera2Source, StdinMjpegSource
from tests.helpers import FakeCamera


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


def test_picamera2_source_yields_frames_and_releases_camera() -> None:
    camera = FakeCamera()
    source = Picamera2Source(lambda: camera, jpeg_quality=80)

    frames = source.frames()
    assert next(frames) == b"JPEG"
    assert camera.started
    assert camera.options["quality"] == 80

    frames.close()

    assert not camera.started
    assert camera.closed
    assert "quality" not in camera.options


def test_picamera2_source_restores_previous_quality() -> None:
    camera = FakeCamera()
    camera.options["quality"] = 55

    frames = Picamera2Source(lambda: camera).frames()
    next(frames)
    frames.close()

    assert camera.options["quality"] == 55


def test_picamera2_source_releases_camera_when_start_fails() -> None:
    camera = FakeCamera(fail_on_start=True)
    frames = Picamera2Source(lambda: camera).frames()

    with pytest.raises(RuntimeError, match="camera unavailable"):
        next(frames)

    assert camera.closed


def test_probe_creates_and_closes_the_camera() -> None:
    camera = FakeCamera()

    Picamera2Source(lambda: camera).probe()

    assert camera.closed
