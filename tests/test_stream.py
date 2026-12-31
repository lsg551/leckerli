from __future__ import annotations

import contextlib
import time
from collections.abc import Generator
from typing import override

import pytest

from leckerli.lib.camera import FrameSource
from leckerli.server import stream as stream_module
from leckerli.server.stream import (
    SourceError,
    SourceTimeoutError,
    StreamPublisher,
)
from tests.helpers import BrokenSource, FakeSource, SilentSource, wait_until


def _frame_index(frame: bytes) -> int:
    return int(frame.removeprefix(b"frame-"))


def test_source_is_not_consumed_until_somebody_subscribes() -> None:
    source = FakeSource()
    StreamPublisher(source, idle_timeout=0.05)

    assert source.started == 0


def test_subscriber_receives_frames() -> None:
    publisher = StreamPublisher(FakeSource(), idle_timeout=0.05)

    with publisher.subscribe() as frames, contextlib.closing(frames):
        assert next(frames) == b"frame-1"


def test_subscribers_share_a_single_consumer() -> None:
    source = FakeSource()
    publisher = StreamPublisher(source, idle_timeout=0.05)

    with publisher.subscribe() as first, publisher.subscribe() as second:
        assert next(first).startswith(b"frame-")
        assert next(second).startswith(b"frame-")

    assert source.started == 1


def test_new_subscriber_does_not_receive_a_stale_frame() -> None:
    source = FakeSource(interval=0.01)
    publisher = StreamPublisher(source, idle_timeout=5.0)

    with publisher.subscribe() as frames:
        assert next(frames) == b"frame-1"

    assert wait_until(lambda: source.stopped == 0 and _published(publisher) >= 3)

    published_at_subscribe = _published(publisher)
    with publisher.subscribe() as frames, contextlib.closing(frames):
        assert _frame_index(next(frames)) > published_at_subscribe


def test_camera_stops_after_the_idle_timeout() -> None:
    source = FakeSource(interval=0.01)
    publisher = StreamPublisher(source, idle_timeout=0.1)

    with publisher.subscribe() as frames:
        next(frames)

    assert wait_until(lambda: source.stopped == 1)


def test_camera_restarts_for_a_later_subscriber() -> None:
    source = FakeSource(interval=0.01)
    publisher = StreamPublisher(source, idle_timeout=0.05)

    with publisher.subscribe() as frames:
        next(frames)
    assert wait_until(lambda: source.stopped == 1)

    with publisher.subscribe() as frames, contextlib.closing(frames):
        assert next(frames).startswith(b"frame-")

    assert source.started == 2


def test_restart_starts_the_source_again_and_the_stream_goes_on() -> None:
    source = FakeSource(interval=0.01)
    publisher = StreamPublisher(source, idle_timeout=0.5)

    with publisher.subscribe() as frames:
        assert next(frames).startswith(b"frame-")

        publisher.restart()

        # The old source is closed before the new one starts, and the
        # subscriber gets the frames of the new one.
        assert wait_until(lambda: source.started == 2)
        assert source.stopped == 1
        assert next(frames).startswith(b"frame-")


def test_a_restart_that_nobody_waits_for_is_not_kept_for_a_later_viewer() -> None:
    source = FakeSource(interval=0.01)
    publisher = StreamPublisher(source, idle_timeout=0.5)

    publisher.restart()

    with publisher.subscribe() as frames:
        assert next(frames).startswith(b"frame-")
        assert next(frames).startswith(b"frame-")

    # The viewer starts the source with the changed settings anyway; a second
    # start right after would be for nothing.
    assert source.started == 1


def test_subscriber_count_is_released_on_exit() -> None:
    publisher = StreamPublisher(FakeSource(), idle_timeout=0.05)

    with publisher.subscribe():
        pass

    assert publisher._subscribers == 0


def test_source_failure_is_reported_to_the_subscriber() -> None:
    publisher = StreamPublisher(BrokenSource(), idle_timeout=0.05)

    with publisher.subscribe() as frames, pytest.raises(SourceError, match="boom"):
        next(frames)


def test_first_frame_timeout_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stream_module, "FRAME_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(stream_module, "_POLL_SECONDS", 0.02)
    publisher = StreamPublisher(SilentSource(delay=5.0), idle_timeout=0.05)

    with publisher.subscribe() as frames, pytest.raises(SourceTimeoutError):
        next(frames)


def test_a_short_pause_between_frames_does_not_end_the_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stream_module, "FRAME_TIMEOUT_SECONDS", 0.6)
    monkeypatch.setattr(stream_module, "_POLL_SECONDS", 0.02)

    class PausingSource(FrameSource):
        """Frames for longer than the timeout, then a pause shorter than it."""

        @override
        def frames(self) -> Generator[bytes, None, None]:
            for number in range(3):
                yield f"frame-{number + 1}".encode()
                time.sleep(0.2)
            time.sleep(0.25)
            yield b"frame-4"
            time.sleep(0.3)
            yield b"frame-5"

    publisher = StreamPublisher(PausingSource(), idle_timeout=0.05)

    with publisher.subscribe() as frames:
        received = []
        for frame in frames:
            received.append(frame)
            if frame == b"frame-4":
                break

    # The pause came after the time the first frame was allowed; the frames
    # before it kept the stream alive.
    assert received == [b"frame-1", b"frame-2", b"frame-3", b"frame-4"]


def test_exhausted_source_ends_the_stream() -> None:
    publisher = StreamPublisher(FakeSource(count=1, interval=0.0), idle_timeout=0.05)

    with publisher.subscribe() as frames:
        assert next(frames) == b"frame-1"
        with pytest.raises(StopIteration):
            next(frames)


def _published(publisher: StreamPublisher) -> int:
    return publisher._sequence
