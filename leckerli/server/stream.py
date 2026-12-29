"""Fan out frames from a single frame source to any number of subscribers."""

from __future__ import annotations

import threading
import time
from collections.abc import Generator
from contextlib import contextmanager

import structlog

from ..lib.camera import FrameSource

log = structlog.get_logger(__name__)

# How long the source may take for a frame: for the first one and for every
# one after it, because a camera can be slow or pause, for example in the dark.
FRAME_TIMEOUT_SECONDS = 10.0
_POLL_SECONDS = 1.0


class StreamError(RuntimeError):
    """Raised in a subscriber when the video stream cannot be delivered."""


class SourceError(StreamError):
    """The frame source failed."""


class SourceTimeoutError(StreamError):
    """The frame source did not produce a frame in time."""


class StreamPublisher:
    """Fan out frames from one `FrameSource` to any number of subscribers.

    The source is only consumed while at least one subscriber is attached. After
    the last subscriber leaves, consumption stops once `idle_timeout` seconds
    have passed, releasing the camera (see the source's `frames()` teardown). A
    short grace period avoids restarting the camera on quick reloads or tab
    switches.
    """

    def __init__(self, source: FrameSource, *, idle_timeout: float) -> None:
        """Set up the publisher.

        Args:
            source: The frame source, consumed while at least one viewer is
                attached and for `idle_timeout` seconds after the last one.
            idle_timeout: Seconds to keep the source running after the last
                subscriber leaves.
        """
        self._source = source
        # Public, because a saved setting changes it while the server runs.
        self.idle_timeout = idle_timeout

        self._cond = threading.Condition()
        self._latest_frame: bytes | None = None
        self._sequence = 0
        self._subscribers = 0
        self._thread: threading.Thread | None = None
        self._idle_since: float | None = None
        self._error: BaseException | None = None

    @property
    def camera_thread(self) -> threading.Thread | None:
        """The thread that runs the camera now, or None when none does.

        A subscriber that takes no frames, as a recording does, does not learn
        from its frames that the camera has stopped. It can remember the thread
        when its recording starts and see later whether that same thread still
        runs: the thread ends only after a failed camera has been released, so
        a recording that then stops its encoder touches no camera being closed.
        A failed camera that a viewer starts again is another thread.
        """
        thread = self._thread
        return thread if thread is not None and thread.is_alive() else None

    @contextmanager
    def subscribe(self) -> Generator[Generator[bytes, None, None], None, None]:
        """Yield an iterator of frames, starting the source if necessary.

        Must be used as a context manager so the subscriber count is released
        (and the idle timer armed) as soon as the client disconnects.

        Returns:
            A context manager that yields an iterator of the frames published
            while it is active.
        """
        with self._cond:
            self._subscribers += 1
            count = self._subscribers
            self._idle_since = None
            start = self._sequence
            self._start_consumer_locked()

        log.debug("subscriber attached", subscribers=count)

        try:
            yield self._frames(start)
        finally:
            with self._cond:
                self._subscribers -= 1
                count = self._subscribers
                if count <= 0:
                    self._idle_since = time.monotonic()
                    self._cond.notify_all()

            log.debug("subscriber detached", subscribers=count)

    def _frames(self, start: int) -> Generator[bytes, None, None]:
        """Yield the frames published after `start` until the stream ends.

        Args:
            start: Sequence number to start after; frames up to it are skipped.

        Yields:
            The next published frame.

        Raises:
            SourceError: If the frame source failed.
            SourceTimeoutError: If no frame arrives in time.
        """
        last = start
        deadline = time.monotonic() + FRAME_TIMEOUT_SECONDS

        while True:
            with self._cond:
                self._cond.wait_for(
                    lambda last=last: (
                        self._sequence > last or self._error is not None or self._thread is None
                    ),
                    timeout=_POLL_SECONDS,
                )

                if self._error is not None:
                    raise SourceError(str(self._error)) from self._error

                frame: bytes | None = None
                if self._sequence > last:
                    # Deliver frames that were published before the consumer
                    # stopped, then end on the next iteration.
                    frame = self._latest_frame
                    last = self._sequence
                    # The time starts again with every frame, so that a short
                    # pause later on does not end the stream.
                    deadline = time.monotonic() + FRAME_TIMEOUT_SECONDS
                elif self._thread is None:
                    # The consumer is gone (idle stop or exhausted source) and
                    # there is nothing left to deliver.
                    return
                elif time.monotonic() >= deadline:
                    raise SourceTimeoutError("the camera did not produce a frame in time")

            if frame is not None:
                yield frame

    def _start_consumer_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return

        self._error = None
        self._thread = threading.Thread(
            target=self._consume,
            name="leckerli-stream",
            daemon=True,
        )
        self._thread.start()

    def _consume(self) -> None:
        frames = self._source.frames()

        try:
            for frame in frames:
                with self._cond:
                    if self._subscribers == 0:
                        if self._idle_since is None:
                            self._idle_since = time.monotonic()
                        elif time.monotonic() - self._idle_since >= self.idle_timeout:
                            log.info("camera idle, stopping stream")
                            break
                    else:
                        self._idle_since = None

                    self._latest_frame = frame
                    self._sequence += 1
                    self._cond.notify_all()
        except Exception as error:
            with self._cond:
                self._error = error
            log.error("frame source failed", error=str(error), exc_info=True)
        finally:
            # The teardown runs while holding the lock so that a subscriber
            # arriving concurrently either sees a live consumer or starts a new
            # one *after* the camera has been released -- never both at once.
            with self._cond:
                try:
                    frames.close()
                finally:
                    if self._thread is threading.current_thread():
                        self._thread = None
                    self._idle_since = None
                    self._cond.notify_all()
