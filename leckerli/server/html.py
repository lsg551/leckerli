"""The views the server answers with, and the HTML it sends to the pages.

Each endpoint builds one view, such as `RecordingView` or `SettingsView`:
`render` turns it into the HTML for the page, and its `data()` into the JSON
for a program. There is no template engine, so every text is escaped by hand
with `html.escape`. The HTML carries no classes: Tailwind reads only the pages,
and the look of what the server sends is set in `styles/app.src.css`.
"""

from __future__ import annotations

import dataclasses
import html
import math
import traceback
from collections.abc import Mapping, Sequence
from datetime import date, timedelta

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

    # The recording that runs now, or None when none does; the page then gets nothing,
    # which clears the message of an earlier failure.
    recording: RecordingView | None

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return {"status": "dispensed"}


@dataclasses.dataclass(frozen=True, slots=True)
class RecordingsView:
    """The recordings in the folder, and what the page and a program say about them."""

    recordings: list[Recording]
    # The bytes the recordings take, and the bytes the folder may take.
    used: int
    limit: int
    # No recording can start because both switches are turned off.
    turned_off: bool
    # No recording can start because the folder holds all it may.
    full: bool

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

    settings: Settings
    # True when the camera cannot record; the group of the recording settings
    # then says so.
    no_camera: bool
    # True for the answer to a save or a restore: the form then takes the place
    # of the old one on the page, and the message says that the settings were saved.
    saved: bool = False

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return dataclasses.asdict(self.settings)


@dataclasses.dataclass(frozen=True, slots=True)
class ActivityView:
    """The treats of the device: the graph for the page, the days for a program."""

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

    settings: Settings
    # True when the log can be downloaded, which is the case only for the service.
    download: bool

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return {"log": "/api/log" if self.download else None}


@dataclasses.dataclass(frozen=True, slots=True)
class FailureView:
    """Something that failed: the page gets the reason and the log, a program gets an error."""

    # What a program gets as `error`, e.g. "dispense failed".
    code: str
    # What failed, e.g. "Dispensing"; the line of the page starts with it.
    what: str
    error: Exception

    def data(self) -> Mapping[str, object]:
        """Give the JSON a program gets."""
        return {"error": self.code, "detail": str(self.error)}


@dataclasses.dataclass(frozen=True, slots=True)
class TextView:
    """A line of text for the page, and what a program gets instead."""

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


def setting_input(settings: Settings, name: str) -> str:
    """Build the label and the input for one setting.

    The input carries the limits that `Settings` checks, so that the browser
    can point out a wrong value too. A setting that is switched on or off gets
    a box to tick, and one with a fixed set of values gets a select.

    Args:
        settings: The settings whose value the input shows.
        name: The setting to show.

    Returns:
        An HTML fragment for the page.
    """
    if name in TOGGLES:
        ticked = " checked" if getattr(settings, name) else ""
        return (
            f"<label>{html.escape(TOGGLES[name])}"
            f'<input type="checkbox" name="{name}"{ticked}></label>'
        )
    if name == "video_width":
        # The width is the setting; the height follows the recording
        # resolution, so the page shows the size that goes with it.
        label, widths = CHOICES[name]
        current = settings.video_width
        choices = "".join(
            f'<option value="{width}"{" selected" if width == current else ""}>'
            f"{width} x {video_size_for(int(width), settings.recording_resolution)[1]}"
            f"</option>"
            for width in widths
        )
        return (
            f"<label>{html.escape(label)}"
            f'<select name="{name}" data-default="{html.escape(current)}">'
            f"{choices}</select></label>"
        )
    if name in CHOICES:
        label, options = CHOICES[name]
        current = getattr(settings, name)
        choices = "".join(
            f'<option value="{value}"{" selected" if value == current else ""}>'
            f"{html.escape(text)}</option>"
            for value, text in options.items()
        )
        return (
            f"<label>{html.escape(label)}"
            f'<select name="{name}" data-default="{html.escape(current)}">'
            f"{choices}</select></label>"
        )
    label, low, high = FIELDS[name]
    # A whole number may not take decimals; the browser stops them first.
    step = "1" if isinstance(getattr(settings, name), int) else "any"
    # The page says which bitrate fits the resolution and frame rate; it does
    # not change the field, because the bitrate is the owner's choice.
    hint = '<span id="bitrate-hint"></span>' if name == "recording_bitrate" else ""
    return (
        f"<label>{html.escape(label)}"
        f'<input type="number" name="{name}" value="{getattr(settings, name):.12g}"'
        f' min="{low:g}" max="{high:g}" step="{step}"></label>{hint}'
    )


def settings_form(settings: Settings, *, swapped: bool = False, no_camera: bool = False) -> str:
    """Build the form that shows the settings and saves them, in groups.

    The title of each group has an "i" that opens what the group is for
    (`DESCRIPTIONS`). The popover of the browser opens and closes that box, so
    the page needs no script for it.

    Args:
        settings: The settings to show.
        swapped: True for the answer to a save or a restore. htmx then puts
            this form on the page in place of the old one, so that the page
            shows what is stored.
        no_camera: True when the camera cannot record. The group of the
            recording settings then says so.

    Returns:
        An HTML fragment for the page.
    """
    groups = "".join(
        f"<fieldset><legend>{html.escape(title)}"
        f'<button type="button" popovertarget="help-{number}"'
        f' aria-label="About {html.escape(title)}" aria-describedby="help-{number}">'
        f"{icon('info')}</button></legend>"
        f'<div id="help-{number}" popover>{html.escape(DESCRIPTIONS[title])}</div>'
        # A camera that is missing is said next to the switches that need it.
        + (
            "<strong>No camera connected</strong>"
            if no_camera and "recording_auto" in names
            else ""
        )
        + "".join(setting_input(settings, name) for name in names)
        + "</fieldset>"
        for number, (title, names) in enumerate(SECTIONS.items())
    )
    swapped_attribute = ' hx-swap-oob="true"' if swapped else ""
    return (
        f'<form id="settings-form"{swapped_attribute} hx-put="/api/settings"'
        f' hx-target="#settings-message">{groups}</form>'
    )


def settings_actions(settings: Settings) -> str:
    """Build the buttons of the bar at the bottom of the settings page.

    The row always goes to the bar, which is never the main content of an
    answer, so it always carries `hx-swap-oob`.

    Restore defaults sends no values, because the server owns the defaults. It
    is disabled while the defaults are set, because there is nothing to
    restore. htmx asks before it sends, because the owner's own values are
    lost. Save stands outside the form and sends it anyway (`form`), so that it
    is always in reach. It is disabled: the script of the settings page enables
    it when an input differs from the stored value, so that an unchanged form
    is not sent.

    Args:
        settings: The settings to compare with the defaults.

    Returns:
        An HTML fragment for the page.
    """
    disabled = " disabled" if settings == Settings() else ""
    return (
        '<div id="settings-actions" hx-swap-oob="true">'
        f'<button id="restore-defaults" hx-delete="/api/settings"'
        ' hx-target="#settings-message"'
        ' hx-confirm="Restore the default settings? Your own values will be lost."'
        f"{disabled}>Restore defaults</button>"
        '<button id="save" type="submit" form="settings-form" disabled>Save</button></div>'
    )


def settings_html(view: SettingsView) -> str:
    """Build the form and the buttons of the settings for the page, with the message of a save."""
    # The page colours the message green because it is marked with data-saved.
    message = "<p data-saved>Settings saved</p>" if view.saved else ""
    form = settings_form(view.settings, swapped=view.saved, no_camera=view.no_camera)
    return message + form + settings_actions(view.settings)


def logging_html(view: SystemView) -> str:
    """Build the group of the System page that sets the level of the log and downloads it.

    The level is a setting. The script of the page saves it as soon as it is
    chosen and says whether that worked (`system.html`). The download is a
    form of its own: it sends a plain GET to `/api/log`, whose answer is a
    download, so the page stays. The number of days is kept from 1 to 9999
    by the browser and then by the server.
    """
    levels = "".join(
        f'<option value="{level}"{" selected" if level == view.settings.log_level else ""}>'
        f"{html.escape(text)}</option>"
        for level, text in CHOICES["log_level"][1].items()
    )
    return (
        "<fieldset><legend>Logging</legend>"
        '<p><label for="log-level">Log level</label>'
        f'<select id="log-level">{levels}</select>'
        '<output id="log-level-message" aria-live="polite"></output></p>'
        + (
            '<form id="log" action="/api/log" method="get">'
            "<label>The log of"
            ' <span>the last <input type="number" name="days" min="1" max="9999" value="14"'
            " required> days</span></label>"
            '<button type="submit">Download</button></form>'
            if view.download
            else ""
        )
        + "</fieldset>"
    )


def failure_html(view: FailureView) -> str:
    """Build the HTML that tells the page that something failed.

    The page shows the reason when the error has one, and offers the traceback
    in a folded box. The log gets the full error as well.
    """
    error = view.error
    line = f"{view.what} failed"
    text = str(error).strip()
    if text:
        line += f": {html.escape(text.splitlines()[0])}"
    return (
        f"{line}<details><summary>Show the log</summary>"
        f"<pre>{html.escape(''.join(traceback.format_exception(error)))}</pre></details>"
    )


def icon(name: str) -> str:
    """Name an icon of `www/icons.svg` for HTML the server sends.

    Args:
        name: The name of the symbol in the file.

    Returns:
        An `<svg>` element; the stylesheet gives it its size.
    """
    return f'<svg aria-hidden="true"><use href="/icons.svg#{name}"/></svg>'


def recording_html(view: RecordingView) -> str:
    """Build the label and the button of a recording for the main page.

    Both are swapped in outside the target (`hx-swap-oob`), so that every
    answer about a recording updates them, whichever element asked for it.
    The label of a running recording asks the page to look again after
    `view.poll_delay` seconds, because a recording can end earlier than
    planned, and it carries the seconds it has run (`data-elapsed`), from
    which the page counts on. The button of a recording by hand stays after
    its switch is turned off, so that the recording can always end.
    """
    kind = view.kind
    label = '<span id="recording" hx-swap-oob="true"'
    if view.expected:
        label += " data-expected"
    clock = ""
    if kind is not None:
        # How long the recording has run at this moment. The recording may
        # just have ended since its kind was read: then this says nothing.
        elapsed = view.elapsed
        seconds = int(elapsed) if elapsed is not None else 0
        label += (
            f' data-recording data-elapsed="{seconds}"'
            f' hx-get="/api/recording" hx-trigger="load delay:{view.poll_delay}s"'
            ' hx-swap="none"'
        )
        clock = f' <span id="recording-time">{seconds // 60}:{seconds % 60:02d}</span>'
    label += f">recording{clock}</span>"

    button = '<button id="record" type="button" hx-swap-oob="true"'
    icon_name = "camera"
    if kind == Kind.MANUAL:
        # A recording by hand runs. The button stops it, also when the switch
        # was turned off since: the recording must always be able to end.
        button += (
            ' data-recording hx-delete="/api/recording" hx-swap="none"'
            ' title="Stop the recording" aria-label="Stop the recording"'
        )
        icon_name = "stop"
    elif view.manual == Reason.TURNED_OFF:
        # Turned off in the settings: no button at all.
        button += " hidden"
    elif kind is not None:
        button += ' disabled title="A dispense is being recorded"'
    elif view.manual is not None:
        button += f' disabled title="{html.escape(REASON_TEXT[view.manual])}"'
    else:
        button += (
            ' hx-post="/api/recording" hx-swap="none" title="Start a recording"'
            ' aria-label="Start a recording"'
        )
    return f"{label}{button}>{icon(icon_name)}</button>"


def recordings_html(view: RecordingsView) -> str:
    """Build what the recordings page shows: its count, a note, a warning and the boxes.

    The count (the number of videos against the limit) goes into the heading
    of the page, outside the list, so it is swapped in by its id. What is left
    is a line with the note and the warning, and the boxes.
    """
    recordings = view.recordings
    number = len(recordings)
    percent = min(100, round(view.used / view.limit * 100))
    videos = "video" if number == 1 else "videos"
    summary = (
        f'<span id="recordings-summary" hx-swap-oob="true">'
        f"{number} {videos} · {view.used / _MB:.0f}/{view.limit // _MB} MB ({percent}%)</span>"
    )
    # A warning is marked with <strong>, as the HTML carries no classes.
    status = (
        '<p id="recordings-status">'
        + (
            'Recording is turned off. <a href="/settings">Turn it on in the settings</a>.'
            if view.turned_off
            else ""
        )
        + (f"<strong>{html.escape(REASON_TEXT[Reason.FULL])}</strong>" if view.full else "")
        + "</p>"
        if view.turned_off or view.full
        else ""
    )
    boxes = "".join(
        f'<li><video controls preload="none" src="/api/recordings/file?id={recording.id}"'
        + (f' poster="/api/recordings/poster?id={recording.id}"' if recording.has_poster else "")
        + "></video>"
        f'<p><time datetime="{recording.started.isoformat()}">'
        f"{recording.started:%Y-%m-%d %H:%M} UTC</time>"
        f"<br>{recording.seconds:.1f}s · {recording.size / _MB:.1f} MB · "
        f"{KIND_TEXT[recording.kind]}</p>"
        f'<p><a href="/api/recordings/file?id={recording.id}" download="{recording.id}.mp4"'
        f' title="Download" aria-label="Download">{icon("download")}</a>'
        f'<button hx-delete="/api/recordings?id={recording.id}"'
        f' hx-confirm="Delete this recording?" hx-target="#recordings" title="Delete"'
        f' aria-label="Delete">{icon("delete")}</button></p></li>'
        for recording in recordings
    )
    listing = f"<ul>{boxes}</ul>" if recordings else "<p>No recordings yet.</p>"
    return summary + status + listing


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
    """Give the counts that split the days with treats into four groups.

    Args:
        counts: How many treats each day with treats had, in any order.

    Returns:
        The first, second and third quartile, lowest first. A day is darker
        than the days below each quartile its count is above, as GitHub does
        it. Nothing when no day has a treat.
    """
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


def activity_html(view: ActivityView) -> str:
    """Build what the activity page shows: one square per day, coloured by its treats.

    The squares are grouped in weeks from Monday to Sunday, the oldest week
    first, so that they are read in the order of time on every screen: from
    left to right on a wide screen, from top to bottom on a phone
    (`styles/activity.css`). The script of the page places the month names
    and shows what a square says when it is pointed at (`data-tip`). Each
    square says its day and its treats as its accessible name (`aria-label`)
    for a screen reader.
    """
    days = view.days
    level = levels(days)
    today, year, first = view.today, view.year, view.first
    newest = list(days)[-1]
    # The day that names a month carries data-month, for the script of the page.
    names = month_anchors(list(days))
    weeks: list[list[str]] = []
    months = [
        f'<span data-month="{day:%Y-%m}">{_MONTHS[day.month - 1][:3]}</span>' for day in names
    ]
    previous: date | None = None
    for day, count in days.items():
        if previous is None or day.weekday() == 0:
            weeks.append([])
        previous = day
        treats = "no treats" if count == 0 else f"{count} treat" + ("" if count == 1 else "s")
        month = f' data-month="{day:%Y-%m}"' if day in names else ""
        weeks[-1].append(
            f'<div role="gridcell" data-date="{day.isoformat()}" data-level="{level[day]}"'
            f' data-weekday="{day.isoweekday()}"{month}'
            f' tabindex="{0 if day == newest else -1}"'
            f' data-tip="{treats.capitalize()} on {_MONTHS[day.month - 1]} {ordinal(day.day)}"'
            f' aria-label="{treats.capitalize()} on {_WEEKDAYS[day.weekday()]},'
            f' {day.day} {_MONTHS[day.month - 1]} {day.year}"></div>'
        )

    total = sum(days.values())
    options = ['<option value=""' + (" selected" if year is None else "") + ">Last Year</option>"]
    for number in range(today.year, first.year - 1 if first else today.year, -1):
        options.append(
            f'<option value="{number}"{" selected" if number == year else ""}>{number}</option>'
        )
    return (
        f'<p id="activity-summary">{total:,} treat{"" if total == 1 else "s"} in '
        f"{'the last year' if year is None else year}</p>"
        '<div id="activity-plot">'
        f'<div id="activity-months" aria-hidden="true">{"".join(months)}</div>'
        '<div id="activity-weekdays" aria-hidden="true">'
        + "".join(f'<span data-letter="{name[0]}">{name[:3]}</span>' for name in _WEEKDAYS)
        + "</div>"
        '<div id="activity-graph" role="grid" aria-label="Treats per day">'
        + "".join(f'<div role="row">{"".join(week)}</div>' for week in weeks)
        + "</div></div>"
        '<p id="activity-legend" aria-hidden="true"><span>Less</span><span>'
        + "".join(f'<span data-level="{number}"></span>' for number in range(_LEVELS))
        + "</span><span>More</span></p>"
        '<select id="activity-year" name="year" aria-label="Year" hx-swap-oob="true"'
        ' hx-get="/api/activity" hx-trigger="change" hx-include="this" hx-target="#activity">'
        + "".join(options)
        + "</select>"
    )


def render(view: View) -> str:
    """Build the HTML of a view for the page; a program gets `view.data()` instead."""
    match view:
        case RecordingView():
            return recording_html(view)
        case DispensedView():
            return recording_html(view.recording) if view.recording is not None else ""
        case RecordingsView():
            return recordings_html(view)
        case SettingsView():
            return settings_html(view)
        case ActivityView():
            return activity_html(view)
        case SystemView():
            return logging_html(view)
        case FailureView():
            return failure_html(view)
        case TextView():
            return html.escape(view.text)
