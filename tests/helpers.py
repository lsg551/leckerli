"""Shared test doubles and helpers."""

from __future__ import annotations

import http.server
import threading
import time
from collections.abc import Callable, Generator
from datetime import UTC
from functools import partial
from pathlib import Path
from typing import Any, cast, override

from leckerli.activity import Activity
from leckerli.lib.camera import FrameSource
from leckerli.server.api import App, Handler, create_server
from leckerli.service import Journal
from leckerli.settings import SettingsStore

WWW_DIR = Path(__file__).resolve().parent.parent / "leckerli" / "www"
_servers: list[http.server.HTTPServer] = []


def start_server(
    source: FrameSource | None,
    tmp_path: Path,
    settings: str = '{"camera_idle_timeout": 0.2}',
    *,
    www_dir: Path = WWW_DIR,
    activity: Activity | None = None,
    journal: Journal | None = None,
) -> int:
    """Start a server on an ephemeral loopback port.

    The server is stopped when the test ends (`tests/conftest.py`). Its
    settings and its activity log are stored under `tmp_path`, so that no
    test touches the data of the developer.

    Args:
        source: The frame source to stream, or None to leave `/video` unavailable.
        tmp_path: The folder of the test.
        settings: The contents of the config file before the server starts.
            A camera nobody watches switches off quickly, so no test waits
            for it.
        www_dir: The folder with the files of the pages.
        activity: The activity log of the server. By default an empty one in
            `tmp_path`, whose days are counted in UTC whatever the time zone
            of the computer that runs the tests.
        journal: The log of the service, or None to leave `/api/log`
            unavailable, as it is outside the service.

    Returns:
        The port the server listens on.
    """
    config_file = tmp_path / "config.json"
    config_file.write_text(settings)
    server = create_server(
        "localhost",
        0,
        # The class of the server on the Pi, which answers requests in threads.
        cls=http.server.ThreadingHTTPServer,
        settings=SettingsStore(config_file),
        www_dir=www_dir,
        frame_source=source,
        recordings_dir=tmp_path / "recordings",
        activity=activity
        if activity is not None
        else Activity(tmp_path / "activity.jsonl", tz=UTC),
        journal=journal,
    )
    # The server looks for a stop request every 10 ms instead of twice a
    # second, so that stopping it costs a test no half second.
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    ).start()
    _servers.append(server)

    return int(server.server_address[1])


def stop_servers() -> None:
    """Stop the servers that the tests started."""
    while _servers:
        server = _servers.pop()
        server.shutdown()
        server.server_close()


def last_app() -> App:
    """The app of the server that a test started last."""
    # The handlers get the app from `create_server` as a keyword of the partial
    # that makes them, so that is where the server keeps it.
    app = cast("partial[Handler]", _servers[-1].RequestHandlerClass).keywords["app"]
    assert isinstance(app, App)
    return app


class FakeCamera:
    """A stand-in for `picamera2.Picamera2`."""

    def __init__(self, *, fail_on_start: bool = False) -> None:
        self.options: dict[str, Any] = {}
        self.started = False
        self.closed = False
        self.fail_on_start = fail_on_start
        self.frames_captured = 0
        self.streams: list[str] = []
        self.configurations: list[dict[str, Any]] = []
        # The encoders that were started and stopped while the camera ran.
        self.encoders: list[object] = []
        self.stopped_encoders: list[object] = []

    def create_video_configuration(
        self,
        *,
        main: dict[str, Any],
        lores: dict[str, Any] | None = None,
        controls: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {"main": main, "lores": lores, "controls": controls}

    def configure(self, config: dict[str, Any]) -> None:
        self.configurations.append(config)

    def start(self) -> None:
        if self.fail_on_start:
            raise RuntimeError("camera unavailable")
        self.started = True

    def stop(self) -> None:
        self.started = False

    def close(self) -> None:
        self.closed = True

    @property
    def camera_properties(self) -> dict[str, Any]:
        return {"Model": "fake camera"}

    @property
    def sensor_modes(self) -> list[dict[str, Any]]:
        return [
            {
                "format": "SGBRG10_CSI2P",
                "size": (1296, 972),
                "fps": 42.0,
                "crop_limits": (0, 0, 2592, 1944),
            },
            {
                "format": "SGBRG10_CSI2P",
                "size": (1920, 1080),
                "fps": 30.0,
                "crop_limits": (0, 0, 2592, 1944),
            },
        ]

    def capture_file(
        self,
        file: Any,
        format: str,  # noqa: A002 - picamera2 API
        name: str = "main",
    ) -> None:
        self.frames_captured += 1
        self.streams.append(name)
        file.write(b"JPEG")

    def start_encoder(self, encoder: object, output: object) -> None:
        self.encoders.append(encoder)

    def stop_encoder(self, encoder: object) -> None:
        self.stopped_encoders.append(encoder)


# picamera2's encoder and output, left out: any object stands in. The encoder
# stands in for the bitrate and frame rate it was made for.
def FAKE_ENCODER_FACTORY(bitrate: int, fps: int) -> tuple[int, int]:  # noqa: N802 - stands in
    return (bitrate, fps)


def FAKE_OUTPUT_FACTORY(path: Path) -> object:  # noqa: N802 - it stands in for a class
    return path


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


def jpeg(number: int) -> bytes:
    """A frame that stands for a JPEG image of 320 by 240 pixels and carries its number."""
    return b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\xf0\x01\x40\x03\x01\x11\x00frame-%d\xff\xd9" % number


class FakeJpegSource(FrameSource):
    """Like `FakeSource`, with frames that are JPEG images, as the camera delivers them.

    It records by writing one block to the file of the recording, so that a
    storage limit has something to count.
    """

    RECORD_BYTES = 300_000

    def __init__(self, *, interval: float = 0.01) -> None:
        self.interval = interval
        self.started = 0
        self.stopped = 0
        self.recordings: list[Path] = []
        self.stopped_recordings = 0

    @property
    @override
    def can_record(self) -> bool:
        return True

    @override
    def start_recording(self, path: Path) -> None:
        self.recordings.append(path)
        path.write_bytes(b"\0" * self.RECORD_BYTES)

    @override
    def stop_recording(self) -> None:
        self.stopped_recordings += 1

    @override
    def frames(self) -> Generator[bytes, None, None]:
        self.started += 1
        try:
            produced = 0
            while True:
                produced += 1
                yield jpeg(produced)
                time.sleep(self.interval)
        finally:
            self.stopped += 1


class SilentSource(FrameSource):
    """A frame source that never produces a frame."""

    def __init__(self, *, delay: float = 5.0) -> None:
        self.delay = delay

    @override
    def frames(self) -> Generator[bytes, None, None]:
        time.sleep(self.delay)
        yield b"late"  # pragma: no cover - never reached in tests


class FakeJournal(Journal):
    """A stand-in for the journal of the service.

    Its text says how many days it was asked for, so that a test can check
    which log was asked for. One made with an error raises it instead.
    """

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    @override
    def read(self, days: int | None = None) -> bytes:
        if self.error is not None:
            raise self.error
        if days is None:
            return b"The whole log"
        return f"The log since {days} days ago".encode()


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
