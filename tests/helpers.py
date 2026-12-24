"""Shared test doubles."""

from __future__ import annotations

import time
from collections.abc import Callable, Generator
from typing import Any, override

from leckerli.lib.camera import FrameSource


class FakeCamera:
    """A stand-in for `picamera2.Picamera2`."""

    def __init__(self, *, fail_on_start: bool = False) -> None:
        self.options: dict[str, Any] = {}
        self.started = False
        self.closed = False
        self.fail_on_start = fail_on_start
        self.frames_captured = 0

    def start(self) -> None:
        if self.fail_on_start:
            raise RuntimeError("camera unavailable")
        self.started = True

    def stop(self) -> None:
        self.started = False

    def close(self) -> None:
        self.closed = True

    def capture_file(self, file: Any, format: str) -> None:  # noqa: A002 - picamera2 API
        self.frames_captured += 1
        file.write(b"JPEG")


class FakeSource(FrameSource):
    """A frame source that yields distinct frames at a chosen rate."""

    def __init__(self, *, interval: float = 0.01, count: int | None = None) -> None:
        self.interval = interval
        self.count = count
        self.started = 0
        self.stopped = 0

    @override
    def frames(self) -> Generator[bytes, None, None]:
        self.started += 1
        try:
            produced = 0
            while self.count is None or produced < self.count:
                produced += 1
                yield f"frame-{produced}".encode()
                time.sleep(self.interval)
        finally:
            self.stopped += 1


class BrokenSource(FrameSource):
    """A frame source that fails as soon as it is consumed."""

    @override
    def frames(self) -> Generator[bytes, None, None]:
        raise RuntimeError("boom")

        yield  # pragma: no cover - unreachable, makes this a generator


class SilentSource(FrameSource):
    """A frame source that never produces a frame."""

    def __init__(self, *, delay: float = 5.0) -> None:
        self.delay = delay

    @override
    def frames(self) -> Generator[bytes, None, None]:
        time.sleep(self.delay)
        yield b"late"  # pragma: no cover - never reached in tests


def wait_until(predicate: Callable[[], bool], *, timeout: float = 2.0) -> bool:
    """Poll `predicate` until it is true or `timeout` seconds have passed.

    Args:
        predicate: Checked about every 10 ms.
        timeout: How long to keep polling, in seconds.

    Returns:
        True if `predicate` held at a check, False if it never did.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())
