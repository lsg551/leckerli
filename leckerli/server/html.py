"""The HTML that the server sends to the pages.

There is no template engine, so every text is escaped by hand with
`html.escape`. The HTML carries no classes: Tailwind reads only the pages, and
the look of what the server sends is set in `styles/app.src.css`.
"""

from __future__ import annotations

import html
import math
import traceback

from ..settings import (
    CHOICES,
    DESCRIPTIONS,
    FIELDS,
    SECTIONS,
    TOGGLES,
    Settings,
    video_size_for,
)
from .recorder import Kind, Reason, Recorder, Recording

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


def failure_html(what: str, error: Exception) -> str:
    """Build the HTML that tells the page that something failed.

    The page shows the reason when the error has one, and offers the traceback
    in a folded box. The log gets the full error as well.

    Args:
        what: What failed, e.g. "Dispensing".
        error: The error that made it fail.

    Returns:
        An HTML fragment for the page.
    """
    line = f"{what} failed"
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


def recording_html(recorder: Recorder, *, manual: Reason | None, expected: bool) -> str:
    """Build the label and the button of a recording for the main page.

    Both are swapped in outside the target (`hx-swap-oob`), so that every
    answer about a recording updates them, whichever element asked for it.
    The label of a running recording asks the page to look again after
    `_LABEL_POLL_SECONDS` at the most, because a recording can end earlier
    than planned, and it carries the seconds it has run (`data-elapsed`),
    from which the page counts on. The button of a recording by hand stays
    after its switch is turned off, so that the recording can always end.

    Args:
        recorder: The recorder whose state to show.
        manual: Why a recording by hand cannot start now (`Recorder.blocked_by`),
            or None when it can.
        expected: True when a dispense from now on would be recorded.

    Returns:
        An HTML fragment for the page.
    """
    kind = recorder.kind
    label = '<span id="recording" hx-swap-oob="true"'
    if expected:
        label += " data-expected"
    clock = ""
    if kind is not None:
        delay = min(_LABEL_POLL_SECONDS, max(1, math.ceil(recorder.remaining())))
        # How long the recording has run at this moment. The recording may
        # just have ended since its kind was read: then this says nothing.
        elapsed = recorder.elapsed
        seconds = int(elapsed) if elapsed is not None else 0
        label += (
            f' data-recording data-elapsed="{seconds}"'
            f' hx-get="/api/recording" hx-trigger="load delay:{delay}s"'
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
    elif manual == Reason.TURNED_OFF:
        # Turned off in the settings: no button at all.
        button += " hidden"
    elif kind is not None:
        button += ' disabled title="A dispense is being recorded"'
    elif manual is not None:
        button += f' disabled title="{html.escape(REASON_TEXT[manual])}"'
    else:
        button += (
            ' hx-post="/api/recording" hx-swap="none" title="Start a recording"'
            ' aria-label="Start a recording"'
        )
    return f"{label}{button}>{icon(icon_name)}</button>"


def recordings_html(
    recordings: list[Recording], note: str, warning: str, used: int, limit: int
) -> str:
    """Build what the recordings page shows: its count, a note and the boxes.

    The count (the number of videos against the limit) goes into the heading
    of the page, outside the list, so it is swapped in by its id. What is left
    is a line with the note and the warning, and the boxes.

    Args:
        recordings: The recordings, the newest first.
        note: What the owner should know, as HTML, or "" for nothing, e.g.
            that recording is turned off.
        warning: What stops a recording, as HTML, or "" for nothing, e.g.
            that the folder is full.
        used: The bytes the recordings take.
        limit: The bytes the folder may take.

    Returns:
        An HTML fragment for the page.
    """
    number = len(recordings)
    percent = min(100, round(used / limit * 100))
    videos = "video" if number == 1 else "videos"
    summary = (
        f'<span id="recordings-summary" hx-swap-oob="true">'
        f"{number} {videos} · {used / _MB:.0f}/{limit // _MB} MB ({percent}%)</span>"
    )
    status = f'<p id="recordings-status">{note}{warning}</p>' if note or warning else ""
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
