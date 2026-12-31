from datetime import date, timedelta
from typing import cast

import pytest

from leckerli.server.html import ActivityView, RecordingView, levels, month_anchors, ordinal
from leckerli.server.recorder import Kind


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
