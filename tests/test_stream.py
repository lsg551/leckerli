"""Tests for the demand-driven frame publisher."""

from __future__ import annotations

import contextlib

import pytest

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
    monkeypatch.setattr(stream_module, "FIRST_FRAME_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(stream_module, "_POLL_SECONDS", 0.02)
    publisher = StreamPublisher(SilentSource(delay=5.0), idle_timeout=0.05)

    with publisher.subscribe() as frames, pytest.raises(SourceTimeoutError):
        next(frames)


def test_exhausted_source_ends_the_stream() -> None:
    publisher = StreamPublisher(FakeSource(count=1, interval=0.0), idle_timeout=0.05)

    with publisher.subscribe() as frames:
        assert next(frames) == b"frame-1"
        with pytest.raises(StopIteration):
            next(frames)


def _published(publisher: StreamPublisher) -> int:
    return publisher._sequence
