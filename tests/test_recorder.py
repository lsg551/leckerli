from __future__ import annotations

import json
import re
import shutil
import threading
import time
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import override

import pytest
import structlog

from leckerli import __version__
from leckerli.lib.camera import FrameSource
from leckerli.server import recorder as recorder_module
from leckerli.server.recorder import (
    Kind,
    Reason,
    Recorder,
    recording_name,
    recording_start,
)
from leckerli.server.stream import StreamPublisher
from leckerli.settings import Settings
from tests.helpers import BrokenSource, FakeJpegSource, FakeSource, jpeg, wait_until

FOLDER = "recordings"
ON = {"recording_auto": True}


def make(tmp_path: Path, source: FrameSource | None = None, **settings: object) -> Recorder:
    """A recorder over a fake camera that records, with the recording of dispenses switched on."""
    source = source or FakeJpegSource()
    publisher = StreamPublisher(source, idle_timeout=0.2)
    recorder = Recorder(source, publisher, tmp_path / FOLDER)
    recorder.configure(Settings().replace({**ON, **settings}))
    return recorder


def wait_for_the_end(recorder: Recorder) -> None:
    thread = recorder._thread
    assert thread is not None
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert recorder.kind is None


def files(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def record(
    recorder: Recorder, folder: Path, kind: Kind = Kind.DISPENSE, seconds: float = 0.2
) -> list[str]:
    """Record and give the names of the files afterwards."""
    assert recorder.start(kind, seconds) is None
    wait_for_the_end(recorder)
    return files(folder)


def test_a_recording_writes_a_video_a_preview_and_its_details(tmp_path: Path) -> None:
    folder = tmp_path / FOLDER
    source = FakeJpegSource()
    recorder = make(tmp_path, source)

    with structlog.testing.capture_logs() as logs:
        names = record(recorder, folder)

    (name,) = {re.sub(r"\.(mp4|jpg|json)$", "", name) for name in names}
    assert names == [f"{name}.jpg", f"{name}.json", f"{name}.mp4"]
    # The log says when the camera began to record, and where.
    started = next(entry for entry in logs if entry["event"] == "recording started")
    assert started["kind"] == "dispense"
    assert started["path"] == str(tmp_path / FOLDER / f"{name}.mp4.part")
    # The name tells the program, its version and the start in UTC.
    assert name.startswith(f"leckerli-{__version__}-")
    details = json.loads((tmp_path / FOLDER / f"{name}.json").read_text())
    assert details["kind"] == "dispense"
    assert details["started"] == recording_start(name).isoformat()
    assert 0.2 <= details["seconds"] < 2
    # The encoder of the camera wrote the video, to the file being written.
    assert source.recordings == [tmp_path / FOLDER / f"{name}.mp4.part"]
    assert source.stopped_recordings == 1
    assert (tmp_path / FOLDER / f"{name}.mp4").stat().st_size == FakeJpegSource.RECORD_BYTES
    # The first picture of the camera is the preview.
    assert (tmp_path / FOLDER / f"{name}.jpg").read_bytes() == jpeg(1)

    (listed,) = recorder.recordings()
    assert listed.id == name
    assert listed.started == recording_start(name)
    assert listed.kind == "dispense"
    assert listed.size == FakeJpegSource.RECORD_BYTES
    assert listed.has_poster


def test_the_recorder_says_how_long_the_running_recording_has_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = make(tmp_path)
    assert recorder.elapsed is None

    # The count starts when the recording is accepted, on the wall clock.
    wall = time.time()
    monkeypatch.setattr(recorder_module.time, "time", lambda: wall)
    assert recorder.start(Kind.MANUAL, 60) is None
    assert recorder.elapsed == 0

    wall += 65
    assert recorder.elapsed == 65

    recorder.stop()
    wait_for_the_end(recorder)
    assert recorder.elapsed is None


def test_a_recording_switches_the_camera_on_when_nobody_watches(tmp_path: Path) -> None:
    source = FakeJpegSource()
    recorder = make(tmp_path, source)
    assert source.started == 0

    record(recorder, tmp_path / FOLDER)

    assert source.started == 1


def test_a_second_dispense_makes_the_clip_longer(tmp_path: Path) -> None:
    recorder = make(tmp_path)
    started = time.monotonic()
    assert recorder.start(Kind.DISPENSE, 0.2) is None
    time.sleep(0.1)
    assert recorder.start(Kind.DISPENSE, 0.3) is None

    wait_for_the_end(recorder)
    assert time.monotonic() - started >= 0.35
    assert len(recorder.recordings()) == 1


def test_a_dispense_during_a_recording_by_hand_is_covered_by_it(tmp_path: Path) -> None:
    recorder = make(tmp_path)
    assert recorder.start(Kind.MANUAL, 5) is None
    assert recorder.kind == Kind.MANUAL

    assert recorder.start(Kind.DISPENSE, 0.2) is None

    # No second clip, and the recording by hand is not cut short.
    assert recorder.kind == Kind.MANUAL
    assert recorder.remaining() > 4
    assert recorder.stop() is True
    wait_for_the_end(recorder)
    assert [listed.kind for listed in recorder.recordings()] == ["manual"]


def test_a_recording_by_hand_ends_when_it_is_stopped(tmp_path: Path) -> None:
    recorder = make(tmp_path)
    assert recorder.start(Kind.MANUAL, 30) is None

    assert recorder.stop() is True
    wait_for_the_end(recorder)

    assert recorder.stop() is False
    assert len(recorder.recordings()) == 1


def test_a_recording_by_hand_ends_at_its_timeout(tmp_path: Path) -> None:
    recorder = make(tmp_path)
    started = time.monotonic()

    assert recorder.start(Kind.MANUAL, 0.2) is None
    wait_for_the_end(recorder)

    assert time.monotonic() - started < 2
    assert len(recorder.recordings()) == 1


def test_a_second_recording_by_hand_is_refused(tmp_path: Path) -> None:
    recorder = make(tmp_path)
    assert recorder.start(Kind.MANUAL, 30) is None

    assert recorder.start(Kind.MANUAL, 30) == Reason.BUSY

    recorder.stop()
    wait_for_the_end(recorder)


class DiesMidway(FakeJpegSource):
    """A camera that fails after a few frames, as one with a loose cable does."""

    # How often the camera had been released when the encoder was stopped.
    released_at_stop = -1

    @override
    def frames(self) -> Generator[bytes, None, None]:
        self.started += 1
        try:
            for number in range(5):
                yield jpeg(number)
                time.sleep(0.01)
            raise RuntimeError("camera lost")
        finally:
            self.stopped += 1

    @override
    def stop_recording(self) -> None:
        self.released_at_stop = self.stopped
        super().stop_recording()


def test_a_recording_ends_when_the_camera_fails(tmp_path: Path) -> None:
    source = DiesMidway()
    recorder = make(tmp_path, source)
    started = time.monotonic()

    with structlog.testing.capture_logs() as logs:
        assert recorder.start(Kind.MANUAL, 30) is None
        wait_for_the_end(recorder)

    # Long before the 30 seconds of the recording by hand.
    assert time.monotonic() - started < 5
    assert "recording ended early" in [entry["event"] for entry in logs]
    # The encoder was stopped once the failed camera had been released (never
    # while it was being closed), and the clip is kept.
    assert source.released_at_stop == 1
    assert source.stopped_recordings == 1
    assert len(recorder.recordings()) == 1

    # A dispense afterwards gets a clip of its own: no dead recording covers it.
    assert recorder.start(Kind.DISPENSE, 0.2) is None
    wait_for_the_end(recorder)
    assert source.stopped_recordings == 2
    assert len(recorder.recordings()) == 2


class DiesOnce(FakeJpegSource):
    """A camera that fails once, as one with a loose cable that is plugged in again does."""

    @override
    def frames(self) -> Generator[bytes, None, None]:
        if self.started:
            yield from super().frames()
            return
        self.started += 1
        try:
            for number in range(5):
                yield jpeg(number)
                time.sleep(0.01)
            raise RuntimeError("camera lost")
        finally:
            self.stopped += 1


def test_a_recording_ends_when_the_camera_is_started_again_at_once(tmp_path: Path) -> None:
    source = DiesOnce()
    publisher = StreamPublisher(source, idle_timeout=0.2)
    recorder = Recorder(source, publisher, tmp_path / FOLDER)
    recorder.configure(Settings().replace(ON))
    assert recorder.start(Kind.MANUAL, 30) is None
    # The camera fails, and its thread has ended.
    assert wait_until(lambda: source.stopped == 1 and publisher.camera_thread is None)

    # A viewer comes at once and the camera starts again, in another thread
    # than the one the recording began with. The recording must still end.
    with publisher.subscribe() as frames:
        next(frames)
        with structlog.testing.capture_logs() as logs:
            wait_for_the_end(recorder)

    assert "recording ended early" in [entry["event"] for entry in logs]
    assert source.stopped_recordings == 1


def test_a_restart_of_the_camera_waits_for_a_running_recording(tmp_path: Path) -> None:
    source = FakeJpegSource()
    publisher = StreamPublisher(source, idle_timeout=0.2)
    recorder = Recorder(source, publisher, tmp_path / FOLDER)
    recorder.configure(Settings().replace(ON))
    assert recorder.start(Kind.MANUAL, 30) is None

    with publisher.subscribe() as frames, structlog.testing.capture_logs() as logs:
        next(frames)
        publisher.restart()

        # The frames go on from the camera that was already running: the video
        # of the recording may not change while it is written.
        next(frames)
        assert source.started == 1

        recorder.stop()
        wait_for_the_end(recorder)

        # The recording is whole, and the camera starts again for the viewer,
        # whose stream goes on.
        assert len(recorder.recordings()) == 1
        assert "recording ended early" not in [entry["event"] for entry in logs]
        assert wait_until(lambda: source.started == 2)
        assert next(frames)


class SlowStop(FakeJpegSource):
    """A camera whose encoder takes a moment to stop, as closing an mp4 file does."""

    closing = threading.Event()

    @override
    def stop_recording(self) -> None:
        self.closing.set()
        time.sleep(0.5)
        super().stop_recording()


def test_nothing_is_added_to_a_clip_while_its_file_is_being_closed(tmp_path: Path) -> None:
    source = SlowStop()
    recorder = make(tmp_path, source)
    assert recorder.start(Kind.DISPENSE, 0.1) is None
    # The time of the clip is over, and its file is being closed.
    assert source.closing.wait(5)
    assert recorder.kind is Kind.DISPENSE

    # The clip cannot be made longer now; before, the dispense was said to be
    # recorded while nobody recorded it.
    assert recorder.start(Kind.DISPENSE, 0.2) == Reason.BUSY
    wait_for_the_end(recorder)
    assert len(recorder.recordings()) == 1

    # The same while a recording by hand is being closed: it covers no dispense.
    source.closing.clear()
    assert recorder.start(Kind.MANUAL, 0.1) is None
    assert source.closing.wait(5)
    assert recorder.start(Kind.DISPENSE, 0.2) == Reason.BUSY
    wait_for_the_end(recorder)
    assert [listed.kind for listed in recorder.recordings()] == [Kind.MANUAL, Kind.DISPENSE]


# The cameras a recorder can have: one that records, one whose pictures cannot
# be recorded, one that fails at once, and none.
_CAMERAS = {
    "camera": FakeJpegSource,
    "stream only": FakeSource,
    "broken": BrokenSource,
    "none": lambda: None,
}


@pytest.mark.parametrize(
    ("auto", "manual", "camera", "kind", "reason"),
    [
        # Off by default: a dispense is not recorded; a recording by hand may start.
        (False, True, "camera", Kind.DISPENSE, Reason.TURNED_OFF),
        (False, True, "camera", Kind.MANUAL, None),
        (True, False, "camera", Kind.DISPENSE, None),
        (True, False, "camera", Kind.MANUAL, Reason.TURNED_OFF),
        # The switch comes before the camera, whatever the camera is like.
        (False, False, "none", Kind.MANUAL, Reason.TURNED_OFF),
        (True, True, "stream only", Kind.DISPENSE, Reason.NO_CAMERA),
        (True, True, "broken", Kind.MANUAL, Reason.NO_CAMERA),
        (True, True, "none", Kind.MANUAL, Reason.NO_CAMERA),
    ],
)
def test_the_switch_comes_before_the_camera(
    tmp_path: Path,
    auto: bool,
    manual: bool,
    camera: str,
    kind: Kind,
    reason: Reason | None,
) -> None:
    source = _CAMERAS[camera]()
    publisher = StreamPublisher(source, idle_timeout=0.2) if source is not None else None
    recorder = Recorder(source, publisher, tmp_path / FOLDER)
    recorder.configure(Settings(recording_auto=auto, recording_manual=manual))

    assert recorder.can_record is (camera == "camera")
    assert recorder.blocked_by(kind) == reason
    if reason is not None:
        assert recorder.start(kind, 0.1) == reason
    assert files(tmp_path / FOLDER) == []


def test_a_recording_that_reaches_the_storage_limit_is_cut_short(tmp_path: Path) -> None:
    recorder = make(tmp_path, recording_limit_mb=1)
    # Most of the megabyte is taken, so the block of the fake encoder does not fit.
    (tmp_path / FOLDER / "leckerli-0.1.0-20260101-000000-000000.mp4").write_bytes(b"x" * 750_000)

    with structlog.testing.capture_logs() as logs:
        started = time.monotonic()
        assert recorder.start(Kind.DISPENSE, 5) is None
        wait_for_the_end(recorder)

    assert time.monotonic() - started < 3
    assert "recording cut short: the storage limit is reached" in [entry["event"] for entry in logs]
    assert len(recorder.recordings()) == 1


def test_no_recording_starts_when_the_folder_is_full(tmp_path: Path) -> None:
    recorder = make(tmp_path, recording_limit_mb=1)
    (tmp_path / FOLDER / "leckerli-0.1.0-20260101-000000-000000.mp4").write_bytes(b"x" * 1_000_000)

    assert recorder.blocked_by(Kind.DISPENSE) == Reason.FULL

    with structlog.testing.capture_logs() as logs:
        assert recorder.start(Kind.DISPENSE, 0.1) == Reason.FULL

    assert [entry["event"] for entry in logs] == ["recording skipped"]


def test_the_card_keeps_room_for_the_system(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The card is nearly full: 150 MB free, of which the system keeps 100 MB.
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: SimpleNamespace(total=8_000_000_000, used=7_850_000_000, free=150_000_000),
    )
    recorder = make(tmp_path, recording_limit_mb=500)
    (tmp_path / FOLDER / "leckerli-0.1.0-20260101-000000-000000.mp4").write_bytes(b"x" * 50_000_000)

    assert recorder.blocked_by(Kind.MANUAL) == Reason.FULL


def test_a_warning_tells_when_the_card_has_less_room_than_the_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: SimpleNamespace(total=8_000_000_000, used=7_800_000_000, free=200_000_000),
    )
    recorder = Recorder(None, None, tmp_path / FOLDER)

    # Said once, when the limit comes into use, not after every other change.
    # The limit is given because its default is a share of the disk of the
    # computer that runs the tests.
    with structlog.testing.capture_logs() as logs:
        recorder.configure(Settings().replace({**ON, "recording_limit_mb": 500}))
        recorder.configure(
            Settings().replace({**ON, "recording_limit_mb": 500, "jpeg_quality": 80})
        )
        recorder.configure(Settings().replace({**ON, "recording_limit_mb": 1000}))

    warnings = [
        entry for entry in logs if entry["event"] == "the card has less room than the storage limit"
    ]
    assert [entry["limit_mb"] for entry in warnings] == [500, 1000]


def test_a_camera_that_gives_no_frame_leaves_nothing_behind(tmp_path: Path) -> None:
    class BrokenCamera(BrokenSource):
        """A camera that should record, but fails before its first picture."""

        @property
        @override
        def can_record(self) -> bool:
            return True

    recorder = make(tmp_path, BrokenCamera())

    with structlog.testing.capture_logs() as logs:
        assert recorder.start(Kind.DISPENSE, 0.05) is None
        wait_for_the_end(recorder)

    events = [entry["event"] for entry in logs]
    assert "recording ended early" in events
    assert "nothing recorded: the camera gave no frame" in events
    assert files(tmp_path / FOLDER) == []


def fail_while_recording(self: FakeJpegSource, path: Path) -> None:
    path.write_bytes(b"half a video")
    raise OSError(28, "No space left on device")


def fail_while_the_details_are_written(path: Path, text: str) -> None:
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize(
    ("owner", "step", "fail"),
    [
        (FakeJpegSource, "start_recording", fail_while_recording),
        (recorder_module, "atomic_write_text", fail_while_the_details_are_written),
    ],
    ids=["the camera fails", "the card is full when the details are written"],
)
def test_a_failed_recording_is_reported_and_leaves_nothing_behind(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    owner: object,
    step: str,
    fail: Callable[..., None],
) -> None:
    # In the second case the video is written and complete: it must go too,
    # as the page cannot show or delete a video without its details.
    monkeypatch.setattr(owner, step, fail)
    recorder = make(tmp_path)

    with structlog.testing.capture_logs() as logs:
        assert recorder.start(Kind.DISPENSE, 0.05) is None
        wait_for_the_end(recorder)

    entry = next(entry for entry in logs if entry["event"] == "recording failed")
    assert "No space left" in entry["error"]
    assert entry["exc_info"]
    assert files(tmp_path / FOLDER) == []


def test_an_error_in_the_recording_is_logged_not_printed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def bug(self: Recorder, part: Path, poster: Path, room: int) -> None:
        raise ValueError("a mistake in the program")

    monkeypatch.setattr(Recorder, "_write", bug)
    recorder = make(tmp_path)

    with structlog.testing.capture_logs() as logs:
        assert recorder.start(Kind.MANUAL, 1) is None
        wait_for_the_end(recorder)

    entry = next(entry for entry in logs if entry["event"] == "recording failed")
    assert "a mistake in the program" in entry["error"]
    assert entry["exc_info"]


def test_an_unfinished_recording_is_removed_when_the_server_starts(tmp_path: Path) -> None:
    folder = tmp_path / FOLDER
    folder.mkdir()
    for leftover in (
        "leckerli-0.1.0-20260101-000000-000001.mp4.part",
        "leckerli-0.1.0-20260101-000000-000001.mp4",
        "leckerli-0.1.0-20260101-000000-000001.jpg",
        "leckerli-0.1.0-20260101-000000-000001.json.tmp",
        # Details without their video, as a delete by hand on the Pi leaves them.
        "leckerli-0.1.0-20260101-000000-000003.json",
        "leckerli-0.1.0-20260101-000000-000003.jpg",
    ):
        (folder / leftover).write_bytes(b"interrupted")
    write_recording(folder, "leckerli-0.1.0-20260101-000000-000002")

    with structlog.testing.capture_logs() as logs:
        recorder = Recorder(None, None, folder)

    assert files(tmp_path / FOLDER) == [
        "leckerli-0.1.0-20260101-000000-000002.jpg",
        "leckerli-0.1.0-20260101-000000-000002.json",
        "leckerli-0.1.0-20260101-000000-000002.mp4",
    ]
    assert [entry["event"] for entry in logs if entry["log_level"] == "warning"] == [
        "removing an unfinished recording",
        "removing an unfinished recording",
    ]
    assert len(recorder.recordings()) == 1


def write_recording(
    folder: Path,
    identifier: str,
    *,
    started: str = "2026-01-01T00:00:00+00:00",
    kind: str = "dispense",
) -> None:
    """Put the three files of a recording into the folder, as a finished recording leaves them."""
    (folder / f"{identifier}.mp4").write_bytes(b"video")
    (folder / f"{identifier}.jpg").write_bytes(jpeg(1))
    (folder / f"{identifier}.json").write_text(
        json.dumps({"started": started, "seconds": 7.25, "kind": kind})
    )


def test_recordings_are_listed_newest_first_and_deleted(tmp_path: Path) -> None:
    folder = tmp_path / FOLDER
    folder.mkdir()
    write_recording(folder, "leckerli-0.1.0-20261228-140330-000001")
    write_recording(
        folder, "leckerli-0.1.0-20261228-140331-000002", started="2026-12-28T14:03:31.000002+00:00"
    )
    (folder / "leckerli-0.1.0-20261228-140331-000002.jpg").unlink()
    recorder = Recorder(None, None, folder)

    recordings = recorder.recordings()

    assert [recording.id for recording in recordings] == [
        "leckerli-0.1.0-20261228-140331-000002",
        "leckerli-0.1.0-20261228-140330-000001",
    ]
    older, newer = recordings[1], recordings[0]
    assert older.started.isoformat() == "2026-01-01T00:00:00+00:00"
    assert (older.seconds, older.kind, older.size, older.has_poster) == (7.25, "dispense", 5, True)
    assert newer.has_poster is False

    assert recorder.delete(older.id) is True
    assert recorder.delete(older.id) is False
    assert [recording.id for recording in recorder.recordings()] == [newer.id]


def test_a_file_whose_details_are_broken_is_left_out_of_the_list(tmp_path: Path) -> None:
    folder = tmp_path / FOLDER
    folder.mkdir()
    # A file the server did not write is left alone and never counts.
    (folder / "notes.json").write_text("[1, 2]")
    (folder / "drop.mp4").write_bytes(b"a video from elsewhere")
    write_recording(folder, "leckerli-0.1.0-20261228-140330-000001")
    # A kind that this version does not know, as a newer one may write.
    write_recording(folder, "leckerli-0.1.0-20261228-140329-000000", kind="timelapse")
    recorder = Recorder(None, None, folder)
    assert (folder / "notes.json").exists()
    assert (folder / "drop.mp4").exists()
    # A video that disappears while the server runs, as one deleted by hand does.
    (folder / "leckerli-0.1.0-20261228-140330-000001.mp4").unlink()

    with structlog.testing.capture_logs() as logs:
        assert recorder.recordings() == []

    events = [entry["event"] for entry in logs]
    assert "a file in the recordings folder is no recording" in events


def test_the_name_of_a_recording_tells_its_start() -> None:
    started = datetime(2026, 12, 28, 16, 3, 30, 123456, tzinfo=timezone(timedelta(hours=2)))
    name = recording_name(started)

    assert name == f"leckerli-{__version__}-20261228-140330-123456"
    assert recording_start(name) == started.astimezone(UTC)
    with pytest.raises(ValueError, match="is no recording"):
        recording_start("drop")
