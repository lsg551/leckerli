"""HTTP API and static file server."""

from __future__ import annotations

import dataclasses
import html
import json
import traceback
from collections.abc import Callable, Iterator, Mapping
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from itertools import chain
from pathlib import Path
from typing import ClassVar, cast, override
from urllib.parse import parse_qs, urlparse

import structlog

from .. import __version__
from ..lib import motor
from ..lib.camera import FrameSource, Picamera2Source
from ..settings import FIELDS, SECTIONS, Settings, SettingsStore
from .stream import StreamError, StreamPublisher

log = structlog.get_logger(__name__)

SOCKET_TIMEOUT_SECONDS = 15.0
# The settings need a few hundred bytes. Without a limit, a client could make
# the server hold any amount in its memory, and the Pi has 512 MB.
_MAX_BODY_BYTES = 64 * 1024

_FRAME_PREFIX = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
_FRAME_SUFFIX = b"\r\n"


def _setting_input(settings: Settings, name: str) -> str:
    """Build the label and the input for one setting.

    The input carries the limits that `Settings` checks, so that the browser
    can point out a wrong value too.

    Args:
        settings: The settings whose value the input shows.
        name: The setting to show.

    Returns:
        An HTML fragment for the page, with every text in it escaped.
    """
    label, low, high = FIELDS[name]
    # A whole number may not take decimals; the browser stops them first.
    step = "1" if isinstance(getattr(settings, name), int) else "any"
    return (
        f"<label>{html.escape(label)}"
        f'<input type="number" name="{name}" value="{getattr(settings, name):.12g}"'
        f' min="{low:g}" max="{high:g}" step="{step}"></label>'
    )


def _settings_form(settings: Settings, *, swapped: bool = False) -> str:
    """Build the form that shows the settings and saves them, in groups.

    The Save button is disabled: the script of the settings page enables it
    when an input differs from the stored value, so that an unchanged form is
    not sent.

    The HTML carries no classes; the look of the form is set in
    styles/app.src.css.

    Args:
        settings: The settings to show.
        swapped: True for the answer to a save or a restore. htmx then puts
            this form on the page in place of the old one, next to the message,
            so that the page shows what is stored.

    Returns:
        An HTML fragment for the page, with every text in it escaped.
    """
    groups = "".join(
        f"<fieldset><legend>{html.escape(title)}</legend>"
        + "".join(_setting_input(settings, name) for name in names)
        + "</fieldset>"
        for title, names in SECTIONS.items()
    )
    swapped_attribute = ' hx-swap-oob="true"' if swapped else ""
    return (
        f'<form id="settings-form"{swapped_attribute} hx-put="/api/settings"'
        f' hx-target="#settings-message">{groups}<button disabled>Save</button></form>'
    )


def _restore_button(settings: Settings, *, swapped: bool = False) -> str:
    """Build the button that asks the server to store the defaults.

    The server owns the defaults, so the button sends no values. It is
    disabled while the defaults are set, because there is nothing to restore.
    htmx asks before it sends, because the owner's own values are lost.

    Args:
        settings: The settings to compare with the defaults.
        swapped: True for the answer to a save or a restore; see
            `_settings_form`.

    Returns:
        An HTML fragment for the page.
    """
    disabled = " disabled" if settings == Settings() else ""
    swapped_attribute = ' hx-swap-oob="true"' if swapped else ""
    return (
        f'<button id="restore-defaults"{swapped_attribute} hx-delete="/api/settings"'
        ' hx-target="#settings-message"'
        ' hx-confirm="Restore the default settings? Your own values will be lost."'
        f"{disabled}>Restore defaults</button>"
    )


def _failure_html(what: str, error: Exception) -> str:
    """Build the HTML that tells the page that something failed.

    The page shows the reason when the error has one, and offers the traceback
    in a folded box. The log gets the full error as well. The HTML carries no
    classes; the look of the box is set in styles/app.src.css.

    Args:
        what: What failed, e.g. "Dispensing".
        error: The error that made it fail.

    Returns:
        An HTML fragment for the page, with every text in it escaped.
    """
    line = f"{what} failed"
    text = str(error).strip()
    if text:
        line += f": {html.escape(text.splitlines()[0])}"
    return (
        f"{line}<details><summary>Show the log</summary>"
        f"<pre>{html.escape(''.join(traceback.format_exception(error)))}</pre></details>"
    )


class Handler(SimpleHTTPRequestHandler):
    """Serve the video stream, the API and the static web UI."""

    publisher: StreamPublisher | None = None
    # The settings of the device; `create_server` sets it.
    settings: SettingsStore
    # Ends a connection that stops taking data for this long. Without it a
    # viewer that stops reading (a phone leaving the Wi-Fi) keeps its thread
    # and its subscription alive, so the camera would never switch off.
    timeout = SOCKET_TIMEOUT_SECONDS

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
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

        Returns:
            True if the request has the header of htmx.
        """
        return "HX-Request" in self.headers

    @override
    def handle(self) -> None:
        """Handle the requests on one connection.

        A client that hangs up makes reading from or writing to the connection
        fail. That is normal: a browser closes connections that it opened but
        did not use, and a page that is closed while a dispense runs can no
        longer take its answer. It is logged, instead of being printed as a
        traceback by the server module.
        """
        try:
            super().handle()
        except ConnectionError as error:
            log.debug("client hung up", client=self._client(), error=str(error))

    def _client(self) -> str:
        return f"{self.client_address[0]}:{self.client_address[1]}"

    @override
    def log_message(self, format: str, *args: object) -> None:
        # The web server reports every request and every bad request. Left
        # alone, these lines go straight to stderr, past the log.
        line = f"{self.address_string()} - - [{self.log_date_time_string()}] {format % args}"
        log.debug(line)

    @override
    def end_headers(self) -> None:
        # Without a caching header a browser keeps a copy for as long as it
        # sees fit and does not ask again, so an update of the device would
        # not reach a browser that had the page before. `no-cache` keeps the
        # copy but asks on every load whether the file changed; the answers
        # of the API are never kept. A request with a bad request line is
        # answered before it has a path.
        is_api = urlparse(getattr(self, "path", "")).path.startswith("/api/")
        self.send_header("Cache-Control", "no-store" if is_api else "no-cache")
        super().end_headers()

    def _dispatch(self, method: str) -> None:
        """Call the method that `_routes` names for `method` and the path of the request.

        The query string is not part of the path, so `/video?t=...` is `/video`.
        A GET that matches no route serves a static file; any other method is
        answered with 405. A request that changes something must not come from
        another website (see `_from_another_site`).
        """
        if method != "GET" and self._from_another_site():
            self._refuse(403)
            return

        route = self._routes.get((method, urlparse(self.path).path))
        if route is not None:
            route(self)
        elif method == "GET":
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

        Returns:
            True if the header names another host than the request.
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
        publisher = self.publisher
        if publisher is None:
            self._send_json({"error": "video stream unavailable"}, status=503)
            return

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
            try:
                for frame in chain((first,), iterator):
                    self.wfile.write(_FRAME_PREFIX + frame + _FRAME_SUFFIX)
            except StreamError as error:
                log.warning("video stream ended", error=str(error))
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                log.info("video client disconnected", client=self._client())
            else:
                log.info("video client disconnected", client=self._client())

    def _dispense(self) -> None:
        """Dispense a treat and answer the page with HTML to show, or JSON."""
        settings = self.settings.current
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
                _failure_html("Dispensing", error),
                {"error": "dispense failed", "detail": str(error)},
                status=500,
            )
            return

        log.info("dispensed a treat")
        self._answer("Treat dispensed", {"status": "dispensed"})

    def _get_settings(self) -> None:
        """Answer the settings: the form and the button for the page, JSON otherwise."""
        settings = self.settings.current
        self._answer(
            _settings_form(settings) + _restore_button(settings),
            dataclasses.asdict(settings),
        )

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
        current = self.settings.current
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
            settings = self.settings.update(changes)
        except ValueError as error:
            self._answer_invalid_settings(error)
            return
        except OSError as error:
            log.error("saving the settings failed", error=str(error), exc_info=True)
            self._answer(
                _failure_html("Saving the settings", error),
                {"error": "settings not saved", "detail": str(error)},
                status=500,
            )
            return

        # The page also gets a fresh form and button, which show what is stored.
        forms = _settings_form(settings, swapped=True) + _restore_button(settings, swapped=True)
        self._answer(f"Settings saved{forms}", dataclasses.asdict(settings))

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

    def _version(self) -> None:
        """Answer the version of the installed package: text for the page, JSON otherwise."""
        self._answer(html.escape(__version__), {"version": __version__})

    def _settings_page(self) -> None:
        """Serve the settings page at `/settings`, with no file name in the address."""
        self.path = "/settings.html"
        super().do_GET()

    # (HTTP method, path) -> the method that handles it. A new endpoint is a
    # method and a row here.
    _routes: ClassVar[dict[tuple[str, str], Callable[[Handler], None]]] = {
        ("GET", "/video"): _stream_video,
        ("GET", "/settings"): _settings_page,
        ("GET", "/api/version"): _version,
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

    Returns:
        The server, not yet serving.
    """
    if not www_dir.is_dir():
        raise ValueError("www_dir must be a directory")

    Handler.settings = settings
    Handler.publisher = publisher = (
        StreamPublisher(frame_source, idle_timeout=settings.current.camera_idle_timeout)
        if frame_source is not None
        else None
    )

    def apply(current: Settings) -> None:
        # A saved setting takes effect without a restart: the idle timeout
        # before the next frame, the picture quality when the camera starts.
        if publisher is not None:
            publisher.idle_timeout = current.camera_idle_timeout
        if isinstance(frame_source, Picamera2Source):
            frame_source.jpeg_quality = current.jpeg_quality

    apply(settings.current)
    settings.on_change(apply)

    handler = partial(Handler, directory=str(www_dir))
    return cls((host, port), handler)
