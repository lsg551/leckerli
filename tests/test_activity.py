"""The activity log: what is written to it and what is counted from it."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import structlog

from leckerli.activity import DISPENSE, Activity

BERLIN = ZoneInfo("Europe/Berlin")


def lines(*moments: str) -> str:
    """Give the lines of a log for moments in UTC."""
    return "".join(f'{{"at":"{moment}","kind":"dispense"}}\n' for moment in moments)


def test_an_event_is_counted_on_the_day_of_the_device(tmp_path: Path) -> None:
    path = tmp_path / "activity.jsonl"
    path.write_text(
        # Half past midnight in Berlin, once in summer time and once in
        # winter time: in UTC that is the day before.
        lines("2026-06-15T22:30:00+00:00", "2026-01-15T23:30:00+00:00")
        # A line that is no event, and one with a key this version does not
        # know: the first is left out, the second counts like any other.
        + "not an event\n"
        + '{"at":"2026-01-16T12:00:00+00:00","kind":"dispense","from":"a later version"}\n'
    )

    activity = Activity(path, tz=BERLIN)

    assert activity.counts(DISPENSE) == {date(2026, 6, 16): 1, date(2026, 1, 16): 2}
    assert activity.first(DISPENSE) == date(2026, 1, 16)
    # What could not be read was left as it was.
    assert path.read_text().count("\n") == 4


def test_an_event_reaches_the_log_and_the_count(tmp_path: Path) -> None:
    # The folder of the log is made when it does not exist.
    activity = Activity(tmp_path / "data" / "activity.jsonl", tz=BERLIN)

    # Half past midnight on the day Berlin changes to summer time.
    activity.record(DISPENSE, by="page", at=datetime(2026, 3, 29, 0, 30, tzinfo=BERLIN))

    assert activity.path.read_text() == (
        '{"at":"2026-03-28T23:30:00+00:00","kind":"dispense","by":"page"}\n'
    )
    assert activity.counts(DISPENSE) == {date(2026, 3, 29): 1}
    # A server that starts again counts the same from the file.
    assert Activity(activity.path, tz=BERLIN).counts(DISPENSE) == {date(2026, 3, 29): 1}


def test_an_incomplete_last_line_is_removed(tmp_path: Path) -> None:
    path = tmp_path / "activity.jsonl"
    # A power cut while the last line was written.
    path.write_text(lines("2026-01-15T10:00:00+00:00") + '{"at":"2026-01-16T10:00')

    activity = Activity(path, tz=UTC)

    assert activity.counts(DISPENSE) == {date(2026, 1, 15): 1}
    assert path.read_text() == lines("2026-01-15T10:00:00+00:00")

    # The next event gets a line of its own, and is not lost at the next start.
    activity.record(DISPENSE, at=datetime(2026, 1, 17, 10, tzinfo=UTC))
    assert Activity(path, tz=UTC).counts(DISPENSE) == {date(2026, 1, 15): 1, date(2026, 1, 17): 1}


def test_an_event_that_cannot_be_written_is_logged_and_not_raised(tmp_path: Path) -> None:
    activity = Activity(tmp_path / "activity.jsonl", tz=UTC)
    # A folder where the file should be.
    activity.path.mkdir()

    with structlog.testing.capture_logs() as logs:
        activity.record(DISPENSE, at=datetime(2026, 1, 17, 10, tzinfo=UTC))

    assert [entry["event"] for entry in logs] == ["event could not be logged"]
    assert activity.counts(DISPENSE) == {}
