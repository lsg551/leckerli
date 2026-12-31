"""The views the server answers with, and the templates that show them on a page.

Each endpoint builds one view, such as `RecordingView` or `SettingsView`:
`render` fills the template of the view for the page, and its `data()` gives
the JSON for a program. The templates lie in `templates/`, and Jinja escapes
every text in them. They carry no classes: Tailwind reads only the pages, and
the look of what the server sends is set in `styles/app.src.css`.
"""

from __future__ import annotations

import dataclasses
import math
import traceback
from collections.abc import Mapping, MutableMapping, Sequence
from datetime import date, timedelta
from typing import Any, ClassVar, cast

import jinja2

from ..activity import shown_days
from ..settings import (
    CHOICES,
    DESCRIPTIONS,
    FIELDS,
    SECTIONS,
    TOGGLES,
    Settings,
    video_size_for,
)
from .recorder import Kind, Reason, Recording

_MB = 1_000_000

# What the page says for a reason that the recorder gives. It names only the
# reasons that can show on the page; `Reason.TURNED_OFF` hides the button instead.
REASON_TEXT = {
    Reason.NO_CAMERA: "No camera connected",
    Reason.FULL: "The folder is full: delete recordings to record new ones.",
}

KIND_TEXT = {Kind.DISPENSE: "auto", Kind.MANUAL: "manual"}

# How long the label of a running recording waits before it asks the server
# again whether the recording still runs, at most. A recording can end before
# the time it was meant to run, so the label must not wait for all of it.
_LABEL_POLL_SECONDS = 10


@dataclasses.dataclass(frozen=True, slots=True)
class RecordingView:
    """The state of a recording, for the main page and for a program."""

    template: ClassVar[str] = "recording.html"

    kind: Kind | None
    # The seconds until the recording ends by itself, and how long it has run.
    remaining: float
    elapsed: float | None
    # Why a recording by hand cannot start now (`Recorder.blocked_by`), or None
    # when it can.
    manual: Reason | None
    # True when a dispense from now on would be recorded.
    expected: bool
    # Why the recording that was asked for did not start, if it did not.
    error: str | None = None

    @property
    def poll_delay(self) -> int:
        """Seconds until the label of a running recording asks the server again."""
        return min(_LABEL_POLL_SECONDS, max(1, math.ceil(self.remaining)))

    @property
    def seconds(self) -> int:
        """How long the recording has run, in whole seconds; 0 when none runs.

        The recording may just have ended since its kind was read: then this
        says nothing.
        """
        return int(self.elapsed) if self.elapsed is not None else 0

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return {
            "recording": self.kind,
            "remaining": round(self.remaining, 1),
            # A recording that runs keeps one by hand from starting as well.
            "manual": self.manual is None and self.kind is None,
            "automatic": self.expected,
            **({"error": self.error} if self.error is not None else {}),
        }


@dataclasses.dataclass(frozen=True, slots=True)
class DispensedView:
    """A dispense that worked: its status for a program, and what it changes on the page."""

    template: ClassVar[str] = "dispensed.html"

    # The recording that runs now, or None when none does; the page then gets nothing,
    # which clears the message of an earlier failure.
    recording: RecordingView | None

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return {"status": "dispensed"}


@dataclasses.dataclass(frozen=True, slots=True)
class RecordingsView:
    """The recordings in the folder, and what the page and a program say about them."""

    template: ClassVar[str] = "recordings.html"

    recordings: list[Recording]
    # The bytes the recordings take, and the bytes the folder may take.
    used: int
    limit: int
    # No recording can start because both switches are turned off.
    turned_off: bool
    # No recording can start because the folder holds all it may.
    full: bool

    @property
    def percent(self) -> int:
        """The share of the limit in use, at most 100."""
        return min(100, round(self.used / self.limit * 100))

    @property
    def used_mb(self) -> float:
        """The megabytes the recordings take."""
        return self.used / _MB

    @property
    def limit_mb(self) -> int:
        """The megabytes the folder may take."""
        return self.limit // _MB

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return {
            "recordings": [
                {
                    "id": recording.id,
                    "started": recording.started.isoformat(),
                    "seconds": recording.seconds,
                    "kind": recording.kind,
                    "size": recording.size,
                    "download": f"/api/recordings/file?id={recording.id}",
                }
                for recording in self.recordings
            ],
            "used": self.used,
            "limit": self.limit,
            "notes": ["Recording is turned off."] if self.turned_off else [],
            "warnings": [REASON_TEXT[Reason.FULL]] if self.full else [],
        }


@dataclasses.dataclass(frozen=True, slots=True)
class SettingsView:
    """The settings: the form and the buttons for the page, the values for a program."""

    template: ClassVar[str] = "settings.html"

    settings: Settings
    # True when the camera cannot record; the group of the recording settings
    # then says so.
    no_camera: bool
    # True for the answer to a save or a restore: the form then takes the place
    # of the old one on the page, and the message says that the settings were saved.
    saved: bool = False

    @property
    def values(self) -> Mapping[str, object]:
        """The value of every setting, by name."""
        return dataclasses.asdict(self.settings)

    @property
    def at_defaults(self) -> bool:
        """Tell whether the defaults are set, so that there is nothing to restore."""
        return self.settings == Settings()

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return dataclasses.asdict(self.settings)


@dataclasses.dataclass(frozen=True, slots=True)
class ActivityView:
    """The treats of the device: the graph for the page, the days for a program."""

    template: ClassVar[str] = "activity.html"

    # The treats on every day that had one.
    events: Mapping[date, int]
    today: date
    # The calendar year shown, or None for the last year.
    year: int | None

    @property
    def days(self) -> dict[date, int]:
        """The treats on each day shown, the oldest first and without a gap between the days."""
        return {day: self.events.get(day, 0) for day in shown_days(self.year, self.today)}

    @property
    def first(self) -> date | None:
        """The first day a treat was dispensed on, or None when none was."""
        return min(self.events) if self.events else None

    @property
    def levels(self) -> dict[date, int]:
        """The colour level of every day shown."""
        return levels(self.days)

    @property
    def anchors(self) -> list[date]:
        """The days that name their month; see `month_anchors`."""
        return month_anchors(list(self.days))

    @property
    def newest(self) -> date | None:
        """The newest day shown, which is the stop of the Tab key; None when no day is shown."""
        return max(self.days, default=None)

    @property
    def weeks(self) -> list[list[tuple[date, int]]]:
        """The days shown with their treats, in weeks from Monday to Sunday."""
        weeks: list[list[tuple[date, int]]] = []
        for day, count in self.days.items():
            if not weeks or day.weekday() == 0:
                weeks.append([])
            weeks[-1].append((day, count))
        return weeks

    @property
    def years(self) -> range:
        """The years to choose from, the newest first: from today back to the first treat."""
        return range(self.today.year, self.first.year - 1 if self.first else self.today.year, -1)

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        days = self.days
        return {
            "total": sum(days.values()),
            "all_time": sum(self.events.values()),
            "today": self.events.get(self.today, 0),
            "days": {day.isoformat(): count for day, count in days.items()},
        }


@dataclasses.dataclass(frozen=True, slots=True)
class SystemView:
    """What the System page shows: its groups for the page, data for a program."""

    template: ClassVar[str] = "system.html"

    settings: Settings
    # True when the log can be downloaded, which is the case only for the service.
    download: bool

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return {"log": "/api/log" if self.download else None}


@dataclasses.dataclass(frozen=True, slots=True)
class FailureView:
    """Something that failed: the page gets the reason and the log, a program gets an error."""

    template: ClassVar[str] = "failure.html"

    # What a program gets as `error`, e.g. "dispense failed".
    code: str
    # What failed, e.g. "Dispensing"; the line of the page starts with it.
    what: str
    error: Exception

    @property
    def reason(self) -> str:
        """The first line of what the error says; "" when it says nothing."""
        text = str(self.error).strip()
        return text.splitlines()[0] if text else ""

    @property
    def log(self) -> str:
        """The error with its traceback, as the log shows it."""
        return "".join(traceback.format_exception(self.error))

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return {"error": self.code, "detail": str(self.error)}


@dataclasses.dataclass(frozen=True, slots=True)
class TextView:
    """A line of text for the page, and what a program gets instead."""

    template: ClassVar[str] = "text.html"

    text: str
    # What a program gets, by name.
    fields: dict[str, object]

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return self.fields


# Everything an endpoint can answer with.
type View = (
    RecordingView
    | DispensedView
    | RecordingsView
    | SettingsView
    | ActivityView
    | SystemView
    | FailureView
    | TextView
)


# The names of the days and the months, in English as the rest of the page: the
# device may run in any locale.
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
# The colours of a day in the graph of the activity: no treat, then more and
# more treats (`data-level`); the stylesheet gives them their colour.
_LEVELS = 5


def _quartiles(counts: list[int]) -> list[int]:
    """Give the three quartiles of the counts, lowest first; nothing when there are none."""
    ordered = sorted(counts)
    if not ordered:
        return []
    return [ordered[max(0, len(ordered) * quarter // 4 - 1)] for quarter in (1, 2, 3)]


def ordinal(number: int) -> str:
    """Give a day of a month with the ending that follows it in a date: 1st, 2nd, 3rd, 21st."""
    if 10 <= number % 100 <= 20:
        return f"{number}th"
    ending = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{ending}"


def month_anchors(days: Sequence[date]) -> list[date]:
    """Give the day that names each month in the graph.

    A month is named at its first day when that is a Monday, a Tuesday or a
    Wednesday: the week of that day then holds more days of the new month
    than of the old. Otherwise it is named at the Monday after its first day,
    so that no name stands over a week that mostly belongs to the month
    before. The month the range starts in is cut; it is named at the first
    day shown, unless the next name would stand over the same week or the
    one next to it, as happens to the last days of December next to the first
    week of January. A month whose day lies outside the days shown is not
    named, and so is one whose name would stand over the same week as the
    next.
    """
    anchors: list[date] = []
    for day in days:
        if day.day == 1 or not anchors:
            # The first day shown names its month where it is: there is no
            # month before it in the graph.
            monday_after = day.weekday() > 2 and len(anchors) > 0
            anchors.append(day + timedelta(days=7 - day.weekday()) if monday_after else day)
    shown = set(days)
    anchors = [anchor for anchor in anchors if anchor in shown]

    def column(day: date) -> int:
        """Give the week a day lies in, counted from the first week shown."""
        return (day - days[0]).days // 7

    # A name needs the week after it free before the next name: otherwise the
    # month that starts there is the one named.
    return [
        anchor
        for index, anchor in enumerate(anchors)
        if index == len(anchors) - 1 or column(anchors[index + 1]) - column(anchor) >= 2
    ]


def levels(days: Mapping[date, int]) -> dict[date, int]:
    """Give the colour level of each day, from 0 (no treat) to 4, as GitHub colours its graph.

    The days with treats are split into four groups of equal size, and a day
    is darker than the days below each border its count is above.
    """
    thresholds = _quartiles([count for count in days.values() if count])
    return {
        day: 1 + sum(count > threshold for threshold in thresholds) if count else 0
        for day, count in days.items()
    }


def render(view: View) -> str:
    """Fill the template of the view for the page; a program gets `view.data()` instead."""
    return _environment.get_template(view.template).render(view=view)


_environment = jinja2.Environment(
    loader=jinja2.PackageLoader("leckerli.server", "templates"),
    autoescape=True,
    # A name that a template gets wrong fails the answer, instead of showing
    # nothing where it stood.
    undefined=jinja2.StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
# What the templates use besides their view: the kinds and reasons of a
# recording, what the page says about them, and what a setting is. Jinja types
# its globals by what it puts in them itself, hence the cast.
template_globals: dict[str, object] = {
    "Kind": Kind,
    "Reason": Reason,
    "reason_text": REASON_TEXT,
    "kind_text": KIND_TEXT,
    "sections": SECTIONS,
    "choices": CHOICES,
    "fields": FIELDS,
    "toggles": TOGGLES,
    "descriptions": DESCRIPTIONS,
    "video_size_for": video_size_for,
    "weekdays": _WEEKDAYS,
    "months": _MONTHS,
    "ordinal": ordinal,
    "level_count": _LEVELS,
    "MB": _MB,
}
cast("MutableMapping[str, Any]", _environment.globals).update(template_globals)
