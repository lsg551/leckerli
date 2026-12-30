"""What happened on the device: a log of events, one line each.

`activity.jsonl` in the data folder of the device (`settings.default_data_dir`)
holds one JSON object per line: when it happened, in UTC (`at`), what happened
(`kind`) and whatever else the event says. The file is only appended to, so a
later version can add kinds and keys without touching what is there, and a
reader leaves out what it does not know. A statistic is computed from the
events, so one that is thought of later can use every event ever logged.

The log is read once when the server starts. From then on `Activity` keeps the
count of each kind per day in memory, and every event appends its line and
bumps its count, so answering the page costs no disk access. A day is a day
where the device is: the time zone of the system, with its changes between
summer and winter time.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)

# A treat was dispensed. `by` says who asked for it: "page" or "program".
DISPENSE = "dispense"

# How far back the activity page looks by default: the last year, to the day.
_LAST_YEAR = timedelta(days=365)


def shown_days(year: int | None, today: date) -> list[date]:
    """Give the days that the activity page shows.

    Args:
        year: A calendar year, from its first day up to today; None for the
            last year up to today.
        today: The day the device is in.

    Returns:
        The days, the oldest first. A year that has not begun is no day.
    """
    if year is None:
        return [
            today - _LAST_YEAR + timedelta(days=offset) for offset in range(_LAST_YEAR.days + 1)
        ]
    first = date(year, 1, 1)
    last = min(date(year, 12, 31), today)
    return [first + timedelta(days=offset) for offset in range((last - first).days + 1)]


class Activity:
    """The activity log of one running server, with its events counted per day."""

    def __init__(self, path: Path, *, tz: tzinfo | None = None) -> None:
        """Count what the log holds.

        Args:
            path: The log file. Its folder is made when it does not exist; the
                file when the first event is logged.
            tz: The time zone whose days are counted. None means the time zone
                of the system, which is the one the device is in.
        """
        self.path = path
        self._tz = tz
        self._lock = threading.Lock()
        # The kind of an event -> the days it happened on, with how often.
        self._days: dict[str, dict[date, int]] = {}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            log.error("activity folder not available", path=str(path.parent), error=str(error))
        self._load()

    def _load(self) -> None:
        """Count the events of the log.

        A line that is no event is left out, and the log says which. A power
        cut can tear the last line while it was written; it is cut back to
        the end of the last whole line, so that the next event does not end
        up appended to a half one.
        """
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            log.info("no activity log yet", path=str(self.path))
            return
        except OSError as error:
            log.error("activity log could not be read", path=str(self.path), error=str(error))
            return
        if raw and not raw.endswith(b"\n"):
            whole = raw.rfind(b"\n") + 1
            log.warning(
                "removing an incomplete line at the end of the activity log", path=str(self.path)
            )
            raw = raw[:whole]
            try:
                with self.path.open("r+b") as file:
                    file.truncate(whole)
            except OSError as error:
                log.error(
                    "activity log could not be shortened", path=str(self.path), error=str(error)
                )
        try:
            lines = raw.decode("utf-8").splitlines()
        except UnicodeDecodeError as error:
            log.error("activity log is not text in UTF-8", path=str(self.path), error=str(error))
            return
        for number, line in enumerate(lines, start=1):
            try:
                event: object = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError("the line does not hold an object")
                kind = event["kind"]
                if not isinstance(kind, str):
                    raise ValueError("the event has no kind")
                at = event["at"]
                if not isinstance(at, str):
                    raise ValueError("the event has no time")
                when = datetime.fromisoformat(at)
            except (ValueError, TypeError, KeyError) as error:
                log.warning(
                    "a line of the activity log is no event",
                    path=str(self.path),
                    line=number,
                    error=str(error),
                )
                continue
            self._count(kind, self._day(when))
        log.info("activity log in use", path=str(self.path), events=self._events())

    def _day(self, when: datetime) -> date:
        """Give the day of `when` where the device is.

        Args:
            when: A moment. One without a time zone is a time on the device.
        """
        if when.tzinfo is None:
            when = when.astimezone()
        return datetime.fromtimestamp(when.timestamp(), self._tz).date()

    def _count(self, kind: str, day: date) -> None:
        days = self._days.setdefault(kind, {})
        days[day] = days.get(day, 0) + 1

    def _events(self) -> int:
        return sum(sum(days.values()) for days in self._days.values())

    def record(self, kind: str, *, at: datetime | None = None, **details: object) -> None:
        """Append an event to the log and count it.

        The line reaches the card before this returns, so that a power cut
        right after cannot lose it. An error while writing is logged and not
        raised: what the event belongs to, such as a dispense, has happened
        and must not fail over its statistics.

        Args:
            kind: What happened, e.g. `DISPENSE`.
            at: When it happened, with a time zone. The moment of the call by
                default.
            **details: Whatever else the event says.
        """
        when = at if at is not None else datetime.now(UTC)
        line = (
            json.dumps(
                {"at": when.astimezone(UTC).isoformat(), "kind": kind, **details},
                separators=(",", ":"),
            )
            + "\n"
        )
        with self._lock:
            try:
                with self.path.open("a", encoding="utf-8") as file:
                    file.write(line)
                    file.flush()
                    os.fsync(file.fileno())
            except OSError as error:
                log.error(
                    "event could not be logged", kind=kind, path=str(self.path), error=str(error)
                )
                return
            self._count(kind, self._day(when))

    def today(self) -> date:
        """Give the day the device is in."""
        return self._day(datetime.now())

    def counts(self, kind: str) -> dict[date, int]:
        """Give how often `kind` happened on every day it happened.

        Args:
            kind: The kind of event.

        Returns:
            How often the kind happened on each of its days, by day. A new
            dict: changing it changes nothing in the log.
        """
        with self._lock:
            return dict(self._days.get(kind, {}))

    def first(self, kind: str) -> date | None:
        """Give the first day `kind` happened.

        Args:
            kind: The kind of event.

        Returns:
            The day, or None when the kind never happened.
        """
        days = self.counts(kind)
        return min(days) if days else None
