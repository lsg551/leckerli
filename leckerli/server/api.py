"""HTTP API and static file server."""

from __future__ import annotations

import dataclasses
import html
import json
import re
import socket
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from itertools import chain
from pathlib import Path
from typing import ClassVar, cast, override
from urllib.parse import parse_qs, urlparse

import structlog

from .. import __version__
from .. import logging as log_config
from ..activity import DISPENSE, Activity, shown_days
from ..lib import motor
from ..lib.camera import FrameSource, Picamera2Source, StdinMjpegSource
from ..service import Journal
from ..settings import Settings, SettingsStore
from .html import (
    REASON_TEXT,
    activity_html,
    failure_html,
    logging_html,
    recording_html,
    recordings_html,
    settings_actions,
    settings_form,
)
from .recorder import RECORDING_ID, Kind, Reason, Recorder
from .stream import StreamError, StreamPublisher

log = structlog.get_logger(__name__)

SOCKET_TIMEOUT_SECONDS = 15.0
# The settings need a few hundred bytes. Without a limit, a client could make
# the server hold any amount in its memory, and the Pi has 512 MB.
_MAX_BODY_BYTES = 64 * 1024
# A viewer that reads slowly gets the newest frame, not a queue of old ones: the
# kernel may hold only this much of the stream before a write waits.
_VIDEO_SNDBUF = 64 * 1024
_MB = 1_000_000

_FRAME_PREFIX = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
_FRAME_SUFFIX = b"\r\n"


@dataclasses.dataclass(frozen=True, slots=True)
class App:
    """What the handlers of one server work with; `create_server` builds it."""

    settings: SettingsStore
    publisher: StreamPublisher | None
    recorder: Recorder
    # The log of what happened on the device, which `/api/activity` shows.
    activity: Activity
    # The log of the service in the journal of systemd, which `/api/log` lets
    # the owner download. None outside the service, whose log goes to the
    # terminal.
    journal: Journal | None


class Handler(SimpleHTTPRequestHandler):
    """Serve the video stream, the API and the static web UI."""

    # Ends a connection that stops taking data for this long. Without it a
    # viewer that stops reading (a phone leaving the Wi-Fi) keeps its thread
    # and its subscription alive, so the camera would never switch off.
    timeout = SOCKET_TIMEOUT_SECONDS

    def __init__(
        self,
        request: socket.socket,
        client_address: tuple[str, int],
        server: HTTPServer,
        *,
        app: App,
        directory: str | None = None,
    ) -> None:
        """Make a handler of the server with `app`; it handles its request at once."""
        # The base class handles the request in its `__init__`, so the app is set first.
        self.app = app
        super().__init__(request, client_address, server, directory=directory)

    def _send(
        self,
        body: bytes,
        content_type: str,
        status: int = 200,
        *,
        filename: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if filename is not None:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, data: object, status: int = 200) -> None:
        self._send(json.dumps(data).encode("utf-8"), "application/json", status)

    def _send_html(self, fragment: str, status: int = 200) -> None:
        self._send(fragment.encode("utf-8"), "text/html; charset=utf-8", status)

    def _answer(self, fragment: str, data: object, status: int = 200) -> None:
        """Answer the page with an HTML fragment, or a program with JSON."""
        if self._wants_html():
            self._send_html(fragment, status)
        else:
            self._send_json(data, status)

    def _wants_html(self) -> bool:
        """Tell whether the client wants its answer as HTML for the page.

        The page sends its requests through htmx, which adds the `HX-Request`
        header. Other programs, such as Home Assistant, get JSON.
        """
        return "HX-Request" in self.headers

    @override
    def handle(self) -> None:
        """Handle the requests on one connection.

        A client that hangs up is logged at debug, not printed as a traceback
        by the server module. That is normal: a browser closes connections
        that it opened but did not use.
        """
        try:
            super().handle()
        except ConnectionError as error:
            log.debug("client hung up", client=self._client(), error=str(error))

    def _client(self) -> str:
        return f"{self.client_address[0]}:{self.client_address[1]}"

    def _video_enabled(self) -> bool:
        """Tell whether the settings allow a live picture; they may change while a stream runs."""
        return self.app.settings.current.video_enabled

    @override
    def log_message(self, format: str, *args: object) -> None:
        # The web server reports every request and every bad request. Left
        # alone, these lines go straight to stderr, past the log.
        line = f"{self.address_string()} - - [{self.log_date_time_string()}] {format % args}"
        log.debug(line)

    @override
    def end_headers(self) -> None:
        # Without a caching header a browser keeps its copy for as long as it
        # sees fit, so an update of the device would not reach it. Page files
        # get `no-cache` (the copy is kept, but the browser asks each time
        # whether it changed); `/api/` gets `no-store`. A request with a bad
        # request line is answered before it has a path.
        is_api = urlparse(getattr(self, "path", "")).path.startswith("/api/")
        self.send_header("Cache-Control", "no-store" if is_api else "no-cache")
        super().end_headers()

    def _dispatch(self, method: str) -> None:
        """Call the method that `_routes` names for `method` and the path.

        The query string is not part of the path, so `/video?t=...` is `/video`.
        A GET that matches no row serves a static file, or a page of `_pages`;
        any other method is answered with 405, and a change that another
        website asks for with 403 (`_from_another_site`).
        """
        if method != "GET" and self._from_another_site():
            self._refuse(403)
            return

        path = urlparse(self.path).path
        route = self._routes.get((method, path))
        if route is not None:
            route(self)
        elif method == "GET":
            self.path = self._pages.get(path, self.path)
            super().do_GET()
        else:
            self._refuse(405)

    def _refuse(self, status: int) -> None:
        """Answer `status` without acting on the request, and drop its body.

        A connection that is closed while the body of its request is not read
        is cut off instead of closed, and the client then sees an error
        instead of the answer. So the body is read first. One that is too
        large is left unread, and a `Content-Length` that is no number counts
        as none.

        Args:
            status: The status of the answer.
        """
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if 0 <= length <= _MAX_BODY_BYTES:
            self.rfile.read(length)
        self.send_response(status)
        self.end_headers()

    def _from_another_site(self) -> bool:
        """Tell whether a browser on another website sent this request.

        Browsers name the website that sent a request in the `Origin` header.
        The page of this server has the same host as the request itself.
        Another website has another host, and a hidden frame sends "null".
        Programs such as curl send no header and are allowed.
        """
        origin = self.headers.get("Origin")
        if origin is None:
            return False
        return urlparse(origin).netloc.lower() != self.headers.get("Host", "").lower()

    @override
    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        """Handle a POST request; see `_dispatch`."""
        self._dispatch("POST")

    def do_PUT(self) -> None:
        """Handle a PUT request; see `_dispatch`."""
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        """Handle a DELETE request; see `_dispatch`."""
        self._dispatch("DELETE")

    def _stream_video(self) -> None:
        publisher = self.app.publisher
        if not self._video_enabled():
            self._send_json({"error": "video is turned off"}, status=503)
            return
        if publisher is None:
            self._send_json({"error": "video stream unavailable"}, status=503)
            return

        # A slow viewer must not make the kernel queue old pictures. The newest
        # frame is the one worth showing, so the send buffer stays small.
        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, _VIDEO_SNDBUF)
        with publisher.subscribe() as frames:
            # Wait for the first frame before committing to a 200 response, so
            # that a camera that will not start is reported as 503 rather than
            # as an empty stream.
            iterator: Iterator[bytes] = iter(frames)
            try:
                first = next(iterator)
            except (StreamError, StopIteration) as error:
                log.warning("video stream unavailable", error=repr(error))
                self._send_json({"error": "video stream unavailable"}, status=503)
                return

            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()

            log.info("video client connected", client=self._client())
            # What the viewer got, for the log when the connection ends.
            written = 0
            started = time.monotonic()
            try:
                for frame in chain((first,), iterator):
                    if not self._video_enabled():
                        log.info(
                            "video stream ended",
                            error="video is turned off",
                            frames=written,
                            seconds=round(time.monotonic() - started, 1),
                        )
                        # The server ended the stream; the viewer did not hang up.
                        return
                    self.wfile.write(_FRAME_PREFIX + frame + _FRAME_SUFFIX)
                    written += 1
            except StreamError as error:
                log.warning(
                    "video stream ended",
                    error=str(error),
                    frames=written,
                    seconds=round(time.monotonic() - started, 1),
                )
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                log.info(
                    "video client disconnected",
                    client=self._client(),
                    frames=written,
                    seconds=round(time.monotonic() - started, 1),
                )
            else:
                log.info(
                    "video client disconnected",
                    client=self._client(),
                    frames=written,
                    seconds=round(time.monotonic() - started, 1),
                )

    def _dispense(self) -> None:
        """Dispense a treat; a program gets JSON, the page only what a recording updates on it.

        The page says nothing about a dispense that worked: its button said
        *Dispensing…* while it ran. A failed one gets its reason and its log.
        """
        settings = self.app.settings.current
        # The recording starts before the servo, so that the clip holds the
        # dispense itself. It goes on after the answer, which tells the page so
        # (`_recording_now`).
        self.app.recorder.start(
            Kind.DISPENSE, settings.dispense_duration + settings.recording_after
        )
        try:
            motor.rotate(
                settings.dispense_speed,
                settings.dispense_duration,
                pin=settings.servo_pin,
                # gpiozero takes seconds, the settings milliseconds.
                min_pulse_width=settings.servo_min_pulse_ms / 1000,
                max_pulse_width=settings.servo_max_pulse_ms / 1000,
            )
        except Exception as error:
            log.error("dispense failed", error=str(error), exc_info=True)
            self._answer(
                failure_html("Dispensing", error),
                {"error": "dispense failed", "detail": str(error)},
                status=500,
            )
            return

        log.info("dispensed a treat")
        # The event goes into the activity log, which says who asked for the
        # treat: the page, or a program that sends no header of htmx. A log
        # that cannot be written never fails the dispense (`Activity.record`).
        self.app.activity.record(DISPENSE, by="page" if self._wants_html() else "program")
        # A recording that runs updates the label and the button on the page,
        # out of band; otherwise the answer is empty, which clears the message
        # of an earlier failure.
        state = self._recording_now()[0] if self.app.recorder.kind is not None else ""
        self._answer(state, {"status": "dispensed"})

    def _recording_now(self) -> tuple[str, Reason | None, Reason | None]:
        """Build the label and the button, and say what keeps a recording from starting.

        Each reason is looked up once: every lookup adds up the size of the
        videos and asks the card for its free space.

        Returns:
            The HTML for the page, then why a recording by hand and why a
            recording of a dispense cannot start; None when one can.
        """
        recorder = self.app.recorder
        manual = recorder.blocked_by(Kind.MANUAL)
        automatic = recorder.blocked_by(Kind.DISPENSE)
        fragment = recording_html(recorder, manual=manual, expected=automatic is None)
        return fragment, manual, automatic

    def _recording_answer(self, status: int = 200, error: str | None = None) -> None:
        """Answer the state of a recording.

        The page gets the label and the button; a program gets JSON with the
        kind of the running recording, the seconds left, and whether a
        recording by hand and a recording of a dispense could start now.

        Args:
            status: The status of the answer.
            error: Why the recording that was asked for did not start, if it
                did not.
        """
        recorder = self.app.recorder
        fragment, manual, automatic = self._recording_now()
        data: dict[str, object] = {
            "recording": recorder.kind,
            "remaining": round(recorder.remaining(), 1),
            # A recording that runs keeps one by hand from starting as well.
            "manual": manual is None and recorder.kind is None,
            "automatic": automatic is None,
        }
        if error is not None:
            data["error"] = error
        self._answer(fragment, data, status=status)

    def _recording_state(self) -> None:
        """Answer the state of a recording; see `_recording_answer`."""
        self._recording_answer()

    def _start_recording(self) -> None:
        """Start a recording by hand and answer like `_recording_state`.

        The answer has status 409 when the recording cannot start, and says why.
        """
        minutes = self.app.settings.current.recording_manual_minutes
        reason = self.app.recorder.start(Kind.MANUAL, minutes * 60)
        self._recording_answer(status=200 if reason is None else 409, error=reason)

    def _stop_recording(self) -> None:
        """End the recording that was started by hand, and answer like `_recording_state`.

        The answer waits until the recording has ended, so that it shows the
        state after it; the page would otherwise wait for the next check.
        """
        self.app.recorder.stop()
        self.app.recorder.wait(SOCKET_TIMEOUT_SECONDS)
        self._recording_answer()

    def _recording_id(self) -> str | None:
        """Give the name of the recording that the query string of the request names.

        Returns:
            The name, or None when the query string names none, or no recording.
        """
        # A request may name `id` more than once; the first one counts.
        values = parse_qs(urlparse(self.path).query, keep_blank_values=True).get("id", [""])
        identifier = values[0]
        return identifier if RECORDING_ID.fullmatch(identifier) else None

    def _list_recordings(self) -> None:
        """Answer the recordings and their status: the page for htmx, data for a program."""
        settings = self.app.settings.current
        recordings = self.app.recorder.recordings()
        used = sum(recording.size for recording in recordings)
        limit = settings.recording_limit_mb * _MB
        reasons = {
            self.app.recorder.blocked_by(Kind.DISPENSE),
            self.app.recorder.blocked_by(Kind.MANUAL),
        }
        # A camera that is missing is said on the settings page, next to its
        # settings; here only what stops a recording now.
        full = Reason.FULL in reasons
        # One switch turned off is a setting, which the settings page shows.
        # Only when no recording can start at all does the page say so.
        off = not (settings.recording_auto or settings.recording_manual)
        self._answer(
            recordings_html(
                recordings,
                'Recording is turned off. <a href="/settings">Turn it on in the settings</a>.'
                if off
                else "",
                # A warning is marked with <strong>, as the HTML carries no classes.
                f"<strong>{html.escape(REASON_TEXT[Reason.FULL])}</strong>" if full else "",
                used,
                limit,
            ),
            {
                "recordings": [
                    {
                        "id": recording.id,
                        "started": recording.started.isoformat(),
                        "seconds": recording.seconds,
                        "kind": recording.kind,
                        "size": recording.size,
                        "download": f"/api/recordings/file?id={recording.id}",
                    }
                    for recording in recordings
                ],
                "used": used,
                "limit": limit,
                "notes": ["Recording is turned off."] if off else [],
                "warnings": [REASON_TEXT[Reason.FULL]] if full else [],
            },
        )

    def _recording_file(self) -> None:
        """Send the video of a recording, as the page's player or a download asks for it."""
        path = self._recording_path(".mp4")
        if path is not None:
            self._send_file(path, "video/mp4")

    def _recording_poster(self) -> None:
        """Send the preview picture of a recording."""
        path = self._recording_path(".jpg")
        if path is not None:
            self._send_file(path, "image/jpeg")

    def _send_file(self, path: Path, content_type: str) -> None:
        """Send a file, or only the part of it that the request asks for.

        A video player asks for parts of a video with a `Range` header, and
        Safari plays a video only when the server answers such a request.

        Args:
            path: The file to send.
            content_type: The type of the file, for the header of the answer.
        """
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        requested = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        first, last = cast(tuple[str, str], requested.groups()) if requested else ("", "")
        if first or last:
            if first:
                start = int(first)
                end = min(int(last), end) if last else end
            else:
                # The last n bytes.
                start = max(0, size - int(last))
            if start <= end and start < size:
                status = 206
            else:
                self._refuse(416)
                return

        with path.open("rb") as file:
            file.seek(start)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            left = end - start + 1
            while left > 0:
                chunk = file.read(min(64 * 1024, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def _delete_recording(self) -> None:
        """Remove a recording and answer the list that is left."""
        identifier = self._recording_id()
        if identifier is None or not self.app.recorder.delete(identifier):
            self._answer("No such recording", {"error": "unknown recording"}, status=404)
            return
        self._list_recordings()

    def _recording_path(self, suffix: str) -> Path | None:
        """Give a file of the recording that the query string names, or answer 404.

        Args:
            suffix: Which file of the recording: ".mp4" or ".jpg".

        Returns:
            The file, or None when there is no such recording.
        """
        identifier = self._recording_id()
        path = self.app.recorder.path(identifier, suffix) if identifier is not None else None
        if path is None or not path.is_file():
            self._refuse(404)
            return None
        return path

    def _settings_html(self, swapped: bool = False) -> str:
        """Build the form and the buttons of the bar for the page.

        Args:
            swapped: True for the answer to a save or a restore; see `settings_form`.

        Returns:
            An HTML fragment for the page.
        """
        settings = self.app.settings.current
        return settings_form(
            settings, swapped=swapped, no_camera=not self.app.recorder.can_record
        ) + settings_actions(settings)

    def _get_settings(self) -> None:
        """Answer the settings: the form and the buttons for the page, JSON otherwise."""
        self._answer(self._settings_html(), dataclasses.asdict(self.app.settings.current))

    def _put_settings(self) -> None:
        """Change the settings from the request body and answer like `_get_settings`."""
        try:
            changes = self._changes()
        except ValueError as error:
            self._answer_invalid_settings(error)
            return
        self._save(changes)

    def _restore_defaults(self) -> None:
        """Store the defaults over the current settings and answer like a save.

        The server owns the defaults, so the request carries no values.
        """
        current = self.app.settings.current
        changes = {
            name: value
            for name, value in dataclasses.asdict(Settings()).items()
            if value != getattr(current, name)
        }
        self._save(changes)

    def _save(self, changes: Mapping[str, object]) -> None:
        """Store changes to the settings and answer like `_get_settings`.

        Args:
            changes: The settings to change; see `Settings.replace`.
        """
        try:
            settings = self.app.settings.update(changes)
        except ValueError as error:
            self._answer_invalid_settings(error)
            return
        except OSError as error:
            log.error("saving the settings failed", error=str(error), exc_info=True)
            self._answer(
                failure_html("Saving the settings", error),
                {"error": "settings not saved", "detail": str(error)},
                status=500,
            )
            return

        # The page also gets a fresh form and fresh buttons, which show what is
        # stored. The page colours the message green because it is marked.
        self._answer(
            f"<p data-saved>Settings saved</p>{self._settings_html(swapped=True)}",
            dataclasses.asdict(settings),
        )

    def _changes(self) -> dict[str, object]:
        """Read the settings to change from the body of the request.

        The page sends a form. A program sends a JSON object, and may send a
        part of the settings.

        Returns:
            The settings to change, by name.

        Raises:
            ValueError: If the body is too large or is no JSON object.
        """
        length = int(self.headers.get("Content-Length", 0))
        if length > _MAX_BODY_BYTES:
            raise ValueError("the body is too large")
        body = self.rfile.read(length)
        if self.headers.get_content_type() == "application/json":
            data: object = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError("the body must hold a JSON object")
            return cast(dict[str, object], data)

        # An empty input must reach the settings, which refuse it.
        form = parse_qs(body.decode(), keep_blank_values=True)
        return {name: values[0] for name, values in form.items()}

    def _answer_invalid_settings(self, error: Exception) -> None:
        self._answer(
            html.escape(str(error)),
            {"error": "invalid settings", "detail": str(error)},
            status=400,
        )

    def _activity(self) -> None:
        """Answer the activity of the device: the graph for the page, the days for a program.

        A program gets how many treats were dispensed on every day shown
        (`days`, zeros included, which also says which days are shown), how
        many in total on them and overall, and how many today. The page gets
        the graph; see `html.activity_html`.
        """
        activity = self.app.activity
        try:
            year = self._year()
        except ValueError as error:
            self._answer(
                html.escape(str(error)), {"error": "invalid year", "detail": str(error)}, status=400
            )
            return
        today = activity.today()
        events = activity.counts(DISPENSE)
        days = {day: events.get(day, 0) for day in shown_days(year, today)}
        self._answer(
            activity_html(days, today=today, year=year, first=min(events) if events else None),
            {
                "total": sum(days.values()),
                "all_time": sum(events.values()),
                "today": events.get(today, 0),
                "days": {day.isoformat(): count for day, count in days.items()},
            },
        )

    def _year(self) -> int | None:
        """Give the calendar year the query string names, or None for the last year.

        Returns:
            The year, or None when the query string names none.

        Raises:
            ValueError: If the query string names a year that is no number of
                four digits.
        """
        # A request may name `year` more than once; the first one counts.
        values = parse_qs(urlparse(self.path).query, keep_blank_values=True).get("year", [""])
        year = values[0]
        if not year:
            return None
        if not re.fullmatch(r"[0-9]{4}", year):
            raise ValueError(f"year must be a number of four digits, not {year!r}")
        return int(year)

    def _version(self) -> None:
        """Answer the version of the installed package: text for the page, JSON otherwise."""
        self._answer(html.escape(__version__), {"version": __version__})

    def _system(self) -> None:
        """Answer what the System page shows: its groups for the page, data for a program."""
        download = "/api/log" if self.app.journal is not None else None
        group = logging_html(self.app.settings.current, download=download is not None)
        self._answer(group, {"log": download})

    def _download_log(self) -> None:
        """Send the log of the service as a download, or answer why there is none.

        How many days back the log goes is named in the query string
        (`days`); without it, all of it goes. A program gets the same file.
        """
        try:
            days = self._days()
        except ValueError as error:
            self._send_json({"error": "invalid days", "detail": str(error)}, status=400)
            return
        if self.app.journal is None:
            self._send_json(
                {
                    "error": "log unavailable",
                    "detail": "the log can be downloaded only while leckerli runs as a service",
                },
                status=503,
            )
            return
        try:
            body = self.app.journal.read(days)
        except (OSError, RuntimeError) as error:
            log.warning("the log could not be read", error=str(error))
            self._send_json({"error": "log unavailable", "detail": str(error)}, status=503)
            return
        # The name says when it was downloaded. The log is in UTC, so is the day.
        day = f"{datetime.now(UTC):%Y-%m-%d}"
        self._send(body, "text/plain; charset=utf-8", filename=f"leckerli-{day}.log")

    def _days(self) -> int | None:
        """Give how many days back the log goes that the query string names, or None for all of it.

        Returns:
            The number of days, or None when the query string names none.

        Raises:
            ValueError: If the query string names anything but a whole number
                from 1 to 9999.
        """
        # A request may name `days` more than once; the first one counts.
        values = parse_qs(urlparse(self.path).query, keep_blank_values=True).get("days", [""])
        days = values[0]
        if not days:
            return None
        if not re.fullmatch(r"[1-9][0-9]{0,3}", days):
            raise ValueError(f"days must be a whole number from 1 to 9999, not {days!r}")
        return int(days)

    # The pages whose address has no file name: address -> the file of the page.
    _pages: ClassVar[dict[str, str]] = {
        "/settings": "/settings.html",
        "/recordings": "/recordings.html",
        "/activity": "/activity.html",
        "/system": "/system.html",
    }

    # (HTTP method, path) -> the method that handles it. A new endpoint is a
    # method and a row here.
    _routes: ClassVar[dict[tuple[str, str], Callable[[Handler], None]]] = {
        ("GET", "/video"): _stream_video,
        ("GET", "/api/version"): _version,
        ("GET", "/api/system"): _system,
        ("GET", "/api/log"): _download_log,
        ("GET", "/api/activity"): _activity,
        ("GET", "/api/recording"): _recording_state,
        ("POST", "/api/recording"): _start_recording,
        ("DELETE", "/api/recording"): _stop_recording,
        ("GET", "/api/recordings"): _list_recordings,
        ("GET", "/api/recordings/file"): _recording_file,
        ("GET", "/api/recordings/poster"): _recording_poster,
        ("DELETE", "/api/recordings"): _delete_recording,
        ("POST", "/api/dispense"): _dispense,
        ("GET", "/api/settings"): _get_settings,
        ("PUT", "/api/settings"): _put_settings,
        ("DELETE", "/api/settings"): _restore_defaults,
    }


def create_server(
    host: str,
    port: int,
    *,
    settings: SettingsStore,
    cls: type[HTTPServer] = HTTPServer,
    www_dir: Path,
    frame_source: FrameSource | None = None,
    recordings_dir: Path,
    activity: Activity,
    journal: Journal | None = None,
) -> HTTPServer:
    """Create the HTTP server, wired up with its settings and frame source.

    Args:
        host: Address the server binds to.
        port: Port the server binds to.
        settings: The settings of the device. `/api/settings` shows and changes
            them, and a change takes effect while the server runs.
        cls: The server class to instantiate, e.g. `ThreadingHTTPServer`.
        www_dir: Directory with the static files.
        frame_source: Source of the video stream. Without one, `/video` answers
            503.
        recordings_dir: Folder of the recordings, of dispenses and of the
            recordings started by hand. It is made when it does not exist.
        activity: The log of what happened on the device. Every dispense is
            written to it, and `/api/activity` shows it.
        journal: The log of the service in the journal of systemd, or None
            when there is none, outside the service. `/api/log` sends it as
            a download, and the System page offers that only with one.

    Returns:
        The server, not yet serving.

    Raises:
        ValueError: If `www_dir` is no folder.
    """
    if not www_dir.is_dir():
        raise ValueError("www_dir must be a directory")

    publisher = (
        StreamPublisher(frame_source, idle_timeout=settings.current.camera_idle_timeout)
        if frame_source is not None
        else None
    )
    recorder = Recorder(frame_source, publisher, recordings_dir)
    app = App(
        settings=settings,
        publisher=publisher,
        recorder=recorder,
        activity=activity,
        journal=journal,
    )

    def apply(current: Settings) -> None:
        # A saved setting takes effect without a restart: how long the camera
        # stays on after the last viewer leaves, the pictures of the camera (it
        # starts again for a change while it runs), what and how long a dispense
        # records, and the level of the log.
        if publisher is not None:
            publisher.idle_timeout = current.camera_idle_timeout
        if isinstance(frame_source, (Picamera2Source, StdinMjpegSource)):
            frame_source.recording_bitrate = int(current.recording_bitrate * 1_000_000)
        if isinstance(frame_source, Picamera2Source):
            # The camera reads these when it starts, so one that changed makes
            # it start again. A recording that runs keeps the camera as it is
            # until it ends (`StreamPublisher.restart`).
            starts_again = (
                frame_source.jpeg_quality != current.jpeg_quality
                or frame_source.video_size != current.video_size
                or frame_source.video_fps != current.video_fps
                or frame_source.recording_resolution != current.recording_resolution
                or frame_source.recording_fps != current.recording_fps
            )
            frame_source.jpeg_quality = current.jpeg_quality
            frame_source.video_size = current.video_size
            frame_source.video_fps = current.video_fps
            frame_source.recording_resolution = current.recording_resolution
            frame_source.recording_fps = current.recording_fps
            if starts_again:
                # A camera always has a publisher; see `create_server`.
                assert publisher is not None
                publisher.restart()
        recorder.configure(current)
        log_config.set_level(current.log_level)

    apply(settings.current)
    settings.on_change(apply)

    handler = partial(Handler, app=app, directory=str(www_dir))
    return cls((host, port), handler)
