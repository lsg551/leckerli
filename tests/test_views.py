from datetime import date, timedelta
from typing import cast

import pytest

from leckerli.server.recorder import Kind, Reason
from leckerli.server.views import (
    ActivityView,
    FailureView,
    RecordingsView,
    RecordingView,
    levels,
    month_anchors,
    ordinal,
    render,
)


def days(first: date, count: int) -> list[date]:
    """Give `count` days from `first` on, one day after the other."""
    return [first + timedelta(days=offset) for offset in range(count)]


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        # No treat at all: nothing to split the days by.
        ([0, 0], [0, 0]),
        # A day with a treat is lighter than the darkest level unless it is
        # above every quartile.
        ([0, 1, 1, 1, 1], [0, 1, 1, 1, 1]),
        ([1, 2, 3, 4], [1, 2, 3, 4]),
        ([5, 0, 9], [1, 0, 4]),
        # A day at a quartile is not darker than the days below it.
        ([1, 2, 3, 4, 5, 6, 7, 8], [1, 1, 2, 2, 3, 3, 4, 4]),
    ],
)
def test_a_day_is_darker_above_each_quartile_of_the_days_with_treats(counts, expected) -> None:
    shown = days(date(2025, 1, 1), len(counts))

    assert list(levels(dict(zip(shown, counts, strict=True))).values()) == expected


@pytest.mark.parametrize(
    ("first", "count", "expected"),
    [
        # A month that starts on a Monday, a Tuesday or a Wednesday is named at
        # its first day, one that starts later in the week at the Monday after.
        (
            date(2025, 1, 1),
            365,
            [
                "2025-01-01",
                "2025-02-03",
                "2025-03-03",
                "2025-04-01",
                "2025-05-05",
                "2025-06-02",
                "2025-07-01",
                "2025-08-04",
                "2025-09-01",
                "2025-10-01",
                "2025-11-03",
                "2025-12-01",
            ],
        ),
        # The month the range starts in is cut and is named at its first day.
        (date(2025, 1, 15), 76, ["2025-01-15", "2025-02-03", "2025-03-03"]),
        # The last days of December give way to the first week of January.
        (date(2025, 12, 29), 90, ["2026-01-05", "2026-02-02", "2026-03-02"]),
        # A month whose naming day lies outside the days shown is not named.
        (date(2025, 12, 30), 3, ["2025-12-30"]),
    ],
)
def test_the_day_that_names_a_month(first, count, expected) -> None:
    assert [day.isoformat() for day in month_anchors(days(first, count))] == expected


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (1, "1st"),
        (2, "2nd"),
        (3, "3rd"),
        (4, "4th"),
        (11, "11th"),
        (12, "12th"),
        (13, "13th"),
        (21, "21st"),
        (22, "22nd"),
        (23, "23rd"),
        (31, "31st"),
    ],
)
def test_a_day_of_a_month_gets_the_ending_that_follows_it(number, expected) -> None:
    assert ordinal(number) == expected


@pytest.mark.parametrize(
    ("remaining", "delay"),
    [
        # A recording can end earlier than planned, so the label of a long
        # recording asks again after ten seconds at the most.
        (300, 10),
        (10, 10),
        (9.2, 10),
        # A short one is asked again when it is meant to end, rounded up.
        (5.5, 6),
        (1, 1),
        # One that should have ended is asked again at once.
        (0.2, 1),
        (-3, 1),
    ],
)
def test_the_label_of_a_recording_asks_again_when_it_may_have_ended(remaining, delay) -> None:
    view = RecordingView(
        kind=Kind.MANUAL, remaining=remaining, elapsed=1.0, manual=None, expected=True
    )

    assert view.poll_delay == delay


def test_a_program_gets_the_treats_of_the_days_shown_and_of_today_whatever_year() -> None:
    today = date(2026, 12, 31)
    events = {date(2025, 6, 1): 1, date(2026, 12, 30): 3, today: 2}

    last_year = ActivityView(events=events, today=today, year=None)
    assert last_year.first == date(2025, 6, 1)
    data = last_year.data()
    assert (data["total"], data["all_time"], data["today"]) == (5, 6, 2)
    # Every day of the last year is there, also one without a treat.
    shown = cast("dict[str, int]", data["days"])
    assert (len(shown), shown["2026-12-29"]) == (366, 0)

    year = ActivityView(events=events, today=today, year=2025)
    data = year.data()
    assert (data["total"], data["all_time"], data["today"]) == (1, 6, 2)
    shown = cast("dict[str, int]", data["days"])
    assert (len(shown), shown["2025-06-01"]) == (365, 1)


@pytest.mark.parametrize(
    ("used", "percent"),
    [
        (0, 0),
        (499_999, 50),
        (300_000, 30),
        # Never more than the whole limit.
        (2_000_000, 100),
    ],
)
def test_the_share_of_the_limit_in_use_is_rounded_and_never_above_100(used, percent) -> None:
    view = RecordingsView(recordings=[], used=used, limit=1_000_000, turned_off=False, full=False)

    assert view.percent == percent


def test_the_years_to_choose_from_run_from_today_back_to_the_first_treat() -> None:
    today = date(2026, 12, 31)

    def years(events: dict[date, int]) -> list[int]:
        return list(ActivityView(events=events, today=today, year=None).years)

    # Without a treat there is no year to choose from.
    assert years({}) == []
    assert years({today: 1}) == [2026]
    assert years({date(2025, 6, 1): 1}) == [2026, 2025]
    assert years({date(2024, 12, 31): 1, date(2026, 1, 1): 1}) == [2026, 2025, 2024]


def test_the_squares_are_grouped_in_weeks_from_monday_on() -> None:
    today = date(2025, 12, 31)
    view = ActivityView(events={}, today=today, year=2025)

    weeks = view.weeks
    # 2025 starts on a Wednesday, so the first week is cut: three days of it
    # are shown. The last week holds Monday to Wednesday.
    assert (len(weeks), len(weeks[0]), len(weeks[-1])) == (53, 5, 3)
    assert [day for day, _ in weeks[1]] == days(date(2025, 1, 6), 7)
    # The oldest day comes first, the newest is the stop of the Tab key.
    assert weeks[0][0][0] == date(2025, 1, 1)
    assert view.newest == today
    assert ActivityView(events={}, today=today, year=None).newest == today
    # A year that has not begun shows no day, so nothing is the stop of the Tab key.
    assert ActivityView(events={}, today=today, year=today.year + 1).newest is None


def test_a_failure_shows_the_first_line_of_its_reason_and_the_whole_log() -> None:
    error = RuntimeError("pwm is not enabled\ncheck the cable")
    view = FailureView(code="dispense failed", what="Dispensing", error=error)

    # The reason is the first line; the log holds the whole text.
    assert view.reason == "pwm is not enabled"
    assert "RuntimeError: pwm is not enabled\ncheck the cable\n" in view.log

    # An error that says nothing has no reason, but still a log.
    view = FailureView(code="dispense failed", what="Dispensing", error=RuntimeError())

    assert (view.reason, view.log) == ("", "RuntimeError\n")


@pytest.mark.parametrize(
    ("kind", "manual", "title"),
    [
        (None, Reason.NO_CAMERA, "No camera connected"),
        (None, Reason.FULL, "The folder is full: delete recordings to record new ones."),
        (Kind.DISPENSE, None, "A dispense is being recorded"),
    ],
    ids=["no camera", "full folder", "a dispense is being recorded"],
)
def test_the_record_button_is_disabled_and_says_why_it_cannot_start(kind, manual, title) -> None:
    # No test through the server reaches these states: its camera is always
    # there and its folder never full. The template must still render them.
    view = RecordingView(kind=kind, remaining=60.0, elapsed=None, manual=manual, expected=False)

    assert f'disabled title="{title}">' in render(view)
