"""Record a dispense, or a recording that the owner starts by hand.

The camera's own encoder writes the video while the live stream goes on (see
`lib.camera`). Only the thread of a recording writes to disk. A recording is
three files with one name: the video (`.mp4`), a preview picture (`.jpg`) and
its details (`.json`). The details are written last, so a recording counts as
complete only when they are there.
"""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
import threading
import time
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

import structlog

from .. import __version__
from ..lib.camera import FrameSource
from ..lib.files import atomic_write_text
from ..settings import Settings
from .stream import StreamError, StreamPublisher

log = structlog.get_logger(__name__)

_MB = 1_000_000
# The card keeps this much free for the system, whatever the storage limit says.
_RESERVE_BYTES = 100 * _MB
# How often a recording looks at the size of its file, in seconds. The video
# can therefore grow past the storage limit by about one second of video.
_SIZE_CHECK_SECONDS = 1.0


class Kind(StrEnum):
    """What a recording is: the clip of a dispense, or one started by hand."""

    DISPENSE = "dispense"
    MANUAL = "manual"


class Reason(StrEnum):
    """Why a recording cannot start.

    The log and the JSON answers name them; the page finds its own words for
    them (`html.REASON_TEXT`).
    """

    NO_CAMERA = "no camera"
    TURNED_OFF = "turned off in the settings"
    FULL = "recordings folder full"
    # A recording started by hand cannot start while another recording runs.
    BUSY = "a recording is already running"


# The name of the files of a recording: the program, its version and the time
# of the start in UTC. Requests may name a recording only in this form.
RECORDING_ID = re.compile(r"(?P<name>leckerli-[0-9A-Za-z.]+-(?P<time>[0-9]{8}-[0-9]{6}-[0-9]{6}))")
# The files of a recording: its video, its preview picture or its details, also
# while one is being written. The server touches only files named this way.
_RECORDING_FILE = re.compile(rf"{RECORDING_ID.pattern}\.(mp4|jpg|json)(\.part|\.tmp)?")


@dataclasses.dataclass(frozen=True, slots=True)
class Recording:
    """One recording in the folder."""

    id: str
    started: datetime
    seconds: float
    kind: Kind
    size: int
    has_poster: bool


def recording_name(started: datetime) -> str:
    """Give the name of a recording that starts at a moment.

    Args:
        started: When the recording starts, with a time zone.

    Returns:
        The name of the files of the recording, without a suffix, for example
        `leckerli-0.1.0-20261228-140330-123456`.
    """
    utc = started.astimezone(UTC)
    return f"leckerli-{__version__}-{utc:%Y%m%d-%H%M%S}-{utc.microsecond:06d}"


class Recorder:
    """Record dispenses and recordings started by hand into a folder.

    The server decides here what is recorded and for how long. The folder holds
    at most the storage limit, and never more than the card has to spare: a
    recording that uses up the room ends there, and none is started when
    nothing fits. Nothing is deleted on its own.
    """

    def __init__(
        self, source: FrameSource | None, publisher: StreamPublisher | None, directory: Path
    ) -> None:
        """Set up the recorder.

        Args:
            source: The source of the pictures. One that cannot record, or
                None, leaves recording off; the recordings that exist can
                still be listed.
            publisher: The stream that keeps the camera on while it records.
            directory: The folder of the recordings. It is made when it does
                not exist, and what an earlier run did not finish is removed.
        """
        self._source = source
        self._publisher = publisher
        self._directory = directory
        self._lock = threading.Lock()
        self._auto = False
        self._manual = False
        self._limit = 0
        self._kind: Kind | None = None
        self._deadline = 0.0
        # When the running recording was accepted, on the wall clock: the label
        # of the page counts from there.
        self._started_at: float | None = None
        # True while the thread no longer records and only closes the video
        # file: nothing can be added to that recording.
        self._closing = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._prepare()

    def _prepare(self) -> None:
        """Make the folder, remove what an earlier run did not finish, and log the free space."""
        try:
            created = not self._directory.exists()
            self._directory.mkdir(parents=True, exist_ok=True)
            self._remove_unfinished()
            free = shutil.disk_usage(self._directory).free
        except OSError as error:
            log.error(
                "recordings folder not available",
                path=str(self._directory),
                error=str(error),
            )
            return
        log.info(
            "recordings folder in use",
            path=str(self._directory),
            created=created,
            free_mb=free // _MB,
        )

    def _remove_unfinished(self) -> None:
        """Remove what an interrupted or a half-deleted recording left behind.

        A video without its details, or details without their video, is no
        recording; its files go, as do the temporary files of a write that
        never ended. Files that are not named like a recording are left alone.
        """
        names = set()
        for path in self._directory.iterdir():
            match = _RECORDING_FILE.fullmatch(path.name)
            if match is not None:
                names.add(match["name"])
        for name in sorted(names):
            if (self._directory / f"{name}.json").exists() and (
                self._directory / f"{name}.mp4"
            ).exists():
                continue
            log.warning("removing an unfinished recording", name=name)
            for suffix in (".mp4", ".jpg", ".json", ".json.tmp", ".mp4.part"):
                (self._directory / f"{name}{suffix}").unlink(missing_ok=True)

    def configure(self, settings: Settings) -> None:
        """Take over the settings of a recording; called after every change.

        Args:
            settings: The settings in use.
        """
        limit = settings.recording_limit_mb * _MB
        with self._lock:
            self._auto = settings.recording_auto
            self._manual = settings.recording_manual
            limit_changed = limit != self._limit
            self._limit = limit
        if not limit_changed:
            return
        try:
            free = shutil.disk_usage(self._directory).free
        except OSError:
            return
        if free - _RESERVE_BYTES < limit:
            log.warning(
                "the card has less room than the storage limit",
                free_mb=free // _MB,
                limit_mb=settings.recording_limit_mb,
            )

    @property
    def can_record(self) -> bool:
        """Tell whether a recording can be made at all: there is a camera that records."""
        return self._source is not None and self._publisher is not None and self._source.can_record

    def blocked_by(self, kind: Kind) -> Reason | None:
        """Give what keeps a recording of `kind` from starting: its switch, the camera or the room.

        A recording that runs is not looked at here; `start` answers that.

        Args:
            kind: The kind of recording.

        Returns:
            The reason, or None when only a running recording could keep such
            a recording from starting.
        """
        return self._blocked(kind, *self._space())

    def _blocked(self, kind: Kind, used: int, free: int) -> Reason | None:
        """Give why a recording of `kind` cannot start.

        A switch that is turned off comes first: nothing starts, whatever
        the camera and the card are like.

        Args:
            kind: The kind of recording.
            used: The bytes the folder holds.
            free: The bytes free on the card.
        """
        if not (self._manual if kind == Kind.MANUAL else self._auto):
            return Reason.TURNED_OFF
        if not self.can_record:
            return Reason.NO_CAMERA
        if min(self._limit, free - _RESERVE_BYTES) <= used:
            return Reason.FULL
        return None

    def start(self, kind: Kind, seconds: float) -> Reason | None:
        """Start a recording of `kind` that ends after `seconds` seconds.

        A dispense that comes while its clip runs makes the clip last longer.
        One that comes while a recording started by hand runs is already
        covered by it. While the video file of a recording is being closed,
        nothing starts.

        Args:
            kind: The kind of recording.
            seconds: How long to record from now, in seconds.

        Returns:
            Why no recording of `kind` runs afterwards, or None when one does.
        """
        used, free = self._space()
        reason = self._blocked(kind, used, free)
        if reason is not None:
            # A switch that is off is a setting, not an event on every dispense.
            report = log.debug if reason is Reason.TURNED_OFF else log.info
            report("recording skipped", kind=kind, reason=reason)
            return reason
        with self._lock:
            if self._closing:
                log.info("recording skipped", kind=kind, reason=Reason.BUSY)
                return Reason.BUSY
            if self._kind is not None:
                if self._kind == Kind.MANUAL and kind == Kind.DISPENSE:
                    log.info("recording skipped: the recording started by hand covers the dispense")
                    return None
                if kind == Kind.DISPENSE:
                    # A second dispense while its clip runs: the clip lasts longer.
                    self._deadline = max(self._deadline, time.monotonic() + seconds)
                    return None
                return Reason.BUSY
            room = min(self._limit, free - _RESERVE_BYTES) - used
            if room <= 0:
                log.warning(
                    "recording refused",
                    used_mb=used // _MB,
                    limit_mb=self._limit // _MB,
                    free_mb=free // _MB,
                )
                return Reason.FULL
            self._kind = kind
            self._started_at = time.time()
            self._deadline = time.monotonic() + seconds
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._record,
                args=(room,),
                name="leckerli-recorder",
                daemon=True,
            )
            self._thread.start()
            return None

    def stop(self) -> bool:
        """End the recording that was started by hand.

        Returns:
            True if such a recording was running.
        """
        with self._lock:
            if self._kind != Kind.MANUAL:
                return False
            self._stop.set()
            return True

    def wait(self, seconds: float) -> None:
        """Wait until the thread of the recording has ended, for at most `seconds`.

        Args:
            seconds: How long to wait at most.
        """
        thread = self._thread
        if thread is not None:
            thread.join(timeout=seconds)

    @property
    def kind(self) -> Kind | None:
        """The kind of the recording that runs, or None when none runs."""
        return self._kind

    def remaining(self) -> float:
        """Give the seconds until the running recording ends by itself; 0 when none runs."""
        if self._kind is None:
            return 0.0
        return max(0.0, self._deadline - time.monotonic())

    @property
    def elapsed(self) -> float | None:
        """How long the running recording has run, in seconds; None when none runs.

        The count starts when the recording was accepted, before the camera
        runs, so the video is a little shorter than this.
        """
        if self._started_at is None:
            return None
        return time.time() - self._started_at

    def _space(self) -> tuple[int, int]:
        """Give the bytes the folder holds, and the bytes free on the card."""
        try:
            used = sum(
                path.stat().st_size
                for path in self._directory.glob("*.mp4")
                if RECORDING_ID.fullmatch(path.stem)
            )
            return used, shutil.disk_usage(self._directory).free
        except OSError as error:
            log.error("recordings folder not available", error=str(error))
            return 0, 0

    def _record(self, room: int) -> None:
        """Write one recording; runs in the thread of the recording.

        Args:
            room: The bytes the video may take.
        """
        video = self._directory / f"{recording_name(datetime.now(UTC))}.mp4"
        part = video.with_name(video.name + ".part")
        poster = video.with_suffix(".jpg")
        kind = self._kind
        try:
            seconds = self._write(part, poster, room)
            if seconds is None:
                log.warning("nothing recorded: the camera gave no frame")
            else:
                part.replace(video)
                atomic_write_text(
                    video.with_suffix(".json"),
                    json.dumps(
                        {
                            "started": recording_start(video.stem).isoformat(),
                            "seconds": round(seconds, 1),
                            "kind": kind,
                        },
                        indent=2,
                    )
                    + "\n",
                )
                log.info("recording saved", path=str(video), seconds=round(seconds, 1))
        # A recording must never harm the rest, so every error ends up in the log.
        except Exception as error:
            log.error("recording failed", error=str(error), exc_info=True)
            # What was written goes: a video without its details is no recording,
            # and the page could not delete it.
            for leftover in (part, video, poster):
                leftover.unlink(missing_ok=True)
        finally:
            with self._lock:
                self._kind = None
                self._started_at = None
                self._closing = False

    def _write(self, part: Path, poster: Path, room: int) -> float | None:
        """Record to `part` until the recording ends, and give how long it took.

        Args:
            part: The video file to write.
            poster: The file of the preview picture.
            room: The bytes the video may take.

        Returns:
            The seconds the recording lasted, or None when the camera gave no frame.

        Raises:
            OSError: If a file cannot be written.
            RuntimeError: If the camera cannot record.
        """
        assert self._source is not None
        assert self._publisher is not None
        started = time.monotonic()
        # The video may not change while it is written, so the camera stays as
        # it is until the recording has ended, whatever is saved meanwhile.
        with self._publisher.subscribe(keep_camera=True) as frames:
            # The subscription switched the camera on. Its first picture is the
            # preview of the recording.
            try:
                poster.write_bytes(next(frames))
            except StreamError as error:
                log.warning("recording ended early", error=str(error))
                return None
            self._source.start_recording(part)
            log.info("recording started", kind=self._kind, path=str(part))
            try:
                self._wait(part, room, self._publisher.camera_thread)
            finally:
                # From here on the video file is only closed: a dispense can
                # no longer make the clip longer.
                with self._lock:
                    self._closing = True
                self._source.stop_recording()
        return time.monotonic() - started

    def _wait(self, part: Path, room: int, camera: threading.Thread | None) -> None:
        """Wait for the end of the recording: a stop, its time, the room or the camera.

        The camera may fail while the recording runs, and a viewer may start it
        again at once. No frame is read here, so neither shows by itself: the
        thread that ran the camera is compared instead.

        Args:
            part: The video file, which grows while it is written.
            room: The bytes the video may take.
            camera: The thread that ran the camera when the recording started,
                or None when none did.
        """
        assert self._publisher is not None
        while True:
            pause = min(_SIZE_CHECK_SECONDS, self._deadline - time.monotonic())
            if self._stop.wait(max(0.0, pause)) or pause <= 0.0:
                return
            running = self._publisher.camera_thread
            if running is None or running is not camera:
                log.warning("recording ended early", error="the camera stopped")
                return
            if part.exists() and part.stat().st_size >= room:
                log.info("recording cut short: the storage limit is reached")
                return

    def recordings(self) -> list[Recording]:
        """List the recordings in the folder, the newest first.

        A file whose details cannot be read is left out, and the log says so.
        Files that are not named like a recording are ignored.

        Returns:
            The recordings.
        """
        recordings = []
        for details in self._directory.glob("*.json"):
            if RECORDING_ID.fullmatch(details.stem) is None:
                log.debug("a file in the recordings folder is not a recording", path=str(details))
                continue
            try:
                data: object = json.loads(details.read_text())
                if not isinstance(data, dict):
                    raise ValueError("the file does not hold an object")
                video = details.with_suffix(".mp4")
                started = datetime.fromisoformat(data["started"])
                recordings.append(
                    Recording(
                        video.stem,
                        started,
                        float(data["seconds"]),
                        # A kind this version does not know is no recording here.
                        Kind(str(data["kind"])),
                        video.stat().st_size,
                        video.with_suffix(".jpg").exists(),
                    )
                )
            except (OSError, ValueError, KeyError, TypeError) as error:
                log.warning(
                    "a file in the recordings folder is no recording",
                    path=str(details),
                    error=str(error),
                )
        return sorted(recordings, key=lambda recording: recording.started, reverse=True)

    def path(self, identifier: str, suffix: str) -> Path:
        """Give a file of a recording.

        Args:
            identifier: The name of the recording; see `recording_name`.
            suffix: Which file: ".mp4", ".jpg" or ".json".

        Returns:
            The file, there or not.
        """
        return self._directory / f"{identifier}{suffix}"

    def delete(self, identifier: str) -> bool:
        """Remove a recording: its video, its preview picture and its details.

        Args:
            identifier: The name of the recording; see `recording_name`.

        Returns:
            True when the recording was there.

        Raises:
            OSError: If a file cannot be removed. The files removed before it
                are gone.
        """
        if not self.path(identifier, ".json").exists():
            return False
        for suffix in (".mp4", ".jpg", ".json"):
            self.path(identifier, suffix).unlink(missing_ok=True)
        log.info("recording deleted", id=identifier)
        return True


def recording_start(identifier: str) -> datetime:
    """Give when a recording started, from its name.

    Args:
        identifier: The name of a recording; see `recording_name`.

    Returns:
        The start of the recording, in UTC.

    Raises:
        ValueError: If the name is not the name of a recording.
    """
    match = RECORDING_ID.fullmatch(identifier)
    if match is None:
        raise ValueError(f"{identifier!r} is no recording")
    return datetime.strptime(match["time"], "%Y%m%d-%H%M%S-%f").replace(tzinfo=UTC)
