"""The pages in a real browser.

The other tests look at what the server sends. Only a browser can show that
a page does something with it: htmx putting the answers on the page, and the
scripts of the pages. These tests need Playwright and its Firefox
(`just test-browser`); without them they are skipped.
"""

from __future__ import annotations

import calendar
import dataclasses
import json
import time
import urllib.request
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from leckerli import __version__
from leckerli.activity import DISPENSE
from leckerli.lib import motor
from leckerli.settings import DESCRIPTIONS, Settings
from tests.helpers import FakeJournal, FakeJpegSource, last_app, start_server, wait_until

playwright = pytest.importorskip("playwright.sync_api")

expect = playwright.expect

# The values a CSS property of an element takes over 1.3 seconds: a whole
# cycle of its animation, and more than one. A single look could fall into any
# phase of the animation. `pseudo` names a pseudo-element, or "" for the
# element itself. Returns the values as a list.
_VALUES_OVER_A_CYCLE = """([selector, pseudo, property]) => new Promise((done) => {
    const seen = new Set();
    const timer = setInterval(
        () => seen.add(getComputedStyle(document.querySelector(selector), pseudo)[property]),
        50,
    );
    setTimeout(() => {
        clearInterval(timer);
        done([...seen]);
    }, 1300);
})"""


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A server with the fake camera of the tests and a servo that does nothing.

    The storage limit is 500 MB, the number that the tests of the recordings
    page expect. Its default is a share of the disk of the computer. Its
    journal is a fake one, so that the System page has a log to download.
    """
    monkeypatch.setattr(motor, "rotate", lambda *args, **kwargs: None)
    settings = '{"camera_idle_timeout": 0.2, "recording_limit_mb": 500}'
    port = start_server(FakeJpegSource(), tmp_path, settings, journal=FakeJournal())
    return f"http://localhost:{port}"


@pytest.fixture
def page(origin: str) -> Iterator[Any]:
    """A browser on the main page of the server.

    The fake camera delivers an endless stream of pictures. It would keep the
    page loading, so the browser's requests for it are refused, as when no
    camera is there; the server still records from the camera.
    """
    with playwright.sync_playwright() as tools:
        try:
            browser = tools.firefox.launch()
        except playwright.Error as error:
            pytest.skip(f"no browser for Playwright: {error}")
        page = browser.new_page()
        page.route("**/video*", lambda route: route.abort())
        # htmx sets up the content it swapped in during a later step, and
        # ignores a click or a change before that. The page says on the
        # console when it has done so; `wait_for_htmx` waits for that.
        page.add_init_script(
            "document.addEventListener('htmx:afterSettle',"
            " () => console.debug('htmx:afterSettle'));"
        )
        page.goto(origin)
        yield page
        browser.close()


@contextmanager
def wait_for_htmx(page: Any) -> Generator[None]:
    """Wait, after the block, until htmx has set up what an answer swapped in.

    The block is what brings the content to the page: opening a page, or a
    click that asks for an answer.
    """
    with page.expect_console_message(lambda message: message.text == "htmx:afterSettle"):
        yield


def open_from_menu(page: Any, path: str) -> None:
    """Go from the main page to a page that its menu leads to."""
    page.click('button[aria-label="Menu"]')
    page.click(f'#menu a[href="{path}"]')


def test_the_round_button_starts_and_stops_a_recording(page: Any) -> None:
    # The version is on the System page, not here.
    expect(page.locator("footer")).not_to_contain_text("leckerli v")
    # The server fills the state of the button in.
    expect(page.locator("#record")).to_be_enabled()
    expect(page.locator("#recording")).to_be_hidden()

    page.click("#record")

    expect(page.locator("#recording")).to_be_visible()
    expect(page.locator("#record")).to_have_attribute("title", "Stop the recording")
    # The button that stops the recording stays fully visible, over a whole
    # cycle of any animation: it has to be aimed at.
    assert page.evaluate(_VALUES_OVER_A_CYCLE, ["#record", "", "opacity"]) == ["1"]

    page.click("#record")

    expect(page.locator("#recording")).to_be_hidden()


def test_the_label_counts_how_long_the_recording_runs(page: Any) -> None:
    # The time of the page is set from here on, so that no test has to wait.
    page.clock.install()
    page.reload()
    expect(page.locator("#record")).to_be_enabled()

    page.click("#record")

    expect(page.locator("#recording-time")).to_have_text("0:00")

    # Nine seconds later, by the clock of the page, which counts on from the
    # number the server sent. Not more: after ten seconds the label asks the
    # server again, whose clock did not move.
    page.clock.fast_forward(9000)
    expect(page.locator("#recording-time")).to_have_text("0:09")


def test_the_dispense_button_says_so_while_a_dispense_runs(
    page: Any, origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A dispense that is recorded, and a servo that takes a moment, as a real
    # one does.
    monkeypatch.setattr(motor, "rotate", lambda *args, **kwargs: time.sleep(1.5))
    change = urllib.request.Request(
        f"{origin}/api/settings",
        data=b'{"recording_auto": true, "recording_after": 0.1, "dispense_duration": 0.1}',
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    urllib.request.urlopen(change).close()
    page.reload()
    expect(page.locator("#dispense-label")).to_be_visible()
    expect(page.locator("#dispense-busy")).to_be_hidden()

    page.click("#dispense-button")

    # Until the server answers, the button says so itself. The label of the
    # recording that is expected and the greyed record button come from the
    # page alone as well: htmx marks the Dispense button.
    expect(page.locator("#dispense-label")).to_be_hidden()
    expect(page.locator("#dispense-busy")).to_be_visible()
    expect(page.locator("#recording")).to_be_visible()
    expect(page.locator("#record")).to_have_css("opacity", "0.4")

    # After it ended nothing says that a treat was dispensed: the message stays
    # empty and the button is itself again.
    expect(page.locator("#dispense-label")).to_be_visible()
    expect(page.locator("#dispense-busy")).to_be_hidden()
    expect(page.locator("#message")).to_be_empty()


def test_the_settings_page_saves_only_what_was_changed(
    page: Any, origin: str, tmp_path: Path
) -> None:
    config = tmp_path / "config.json"
    open_from_menu(page, "/settings")
    quality = page.locator('input[name="jpeg_quality"]')
    save = page.locator("#save")
    expect(quality).to_have_value("90")
    # Save is disabled while no input differs from the stored value.
    expect(save).to_be_disabled()

    quality.fill("80")
    expect(save).to_be_enabled()
    # Another device changes a setting in the meantime, as a program can.
    change = urllib.request.Request(
        f"{origin}/api/settings",
        data=b'{"dispense_duration": 4}',
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    urllib.request.urlopen(change).close()
    save.click()

    expect(quality).to_have_value("80")
    expect(save).to_be_disabled()
    # Only the input that differs was sent; the value of the other device stayed.
    stored = json.loads(config.read_text())
    assert (stored["jpeg_quality"], stored["dispense_duration"]) == (80, 4)

    # A form leaves a box that is not ticked out, so the page sends "off" itself.
    page.uncheck('input[name="recording_manual"]')
    save.click()

    assert wait_until(lambda: json.loads(config.read_text())["recording_manual"] is False)

    # A select is sent only when it differs from the value the server sent.
    resolution = page.locator('select[name="video_width"]')
    resolution.select_option("320")
    save.click()

    assert wait_until(lambda: json.loads(config.read_text())["video_width"] == "320")
    expect(resolution).to_have_value("320")
    expect(save).to_be_disabled()


def test_the_bitrate_hint_follows_the_recording_settings(page: Any) -> None:
    open_from_menu(page, "/settings")
    hint = page.locator("#bitrate-hint")
    resolution = page.locator('select[name="recording_resolution"]')
    fps = page.locator('input[name="recording_fps"]')
    live = page.locator('select[name="video_width"] option[value="640"]')

    # About 0.1 bit per pixel and frame: 1296x972 at 30 fps is 4 Mbit/s.
    expect(hint).to_contain_text("4 Mbit/s is a good value for 1296")
    resolution.select_option("1920x1080")
    expect(hint).to_contain_text("6 Mbit/s is a good value for 1920")
    # The live options follow the recording resolution before anything is saved.
    expect(live).to_have_text("640 x 360")

    # The least rate the field takes is 0.5 Mbit/s; an empty frame rate says
    # nothing.
    fps.fill("1")
    expect(hint).to_contain_text("0.5 Mbit/s is a good value for 1920")
    fps.fill("")
    expect(hint).to_have_text("")


def test_the_main_page_follows_the_live_video_setting(origin: str) -> None:
    def set_video(enabled: bool) -> None:
        change = urllib.request.Request(
            f"{origin}/api/settings",
            data=json.dumps({"video_enabled": enabled}).encode(),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        urllib.request.urlopen(change).close()

    with playwright.sync_playwright() as tools:
        try:
            browser = tools.firefox.launch()
        except playwright.Error as error:
            pytest.skip(f"no browser for Playwright: {error}")
        page = browser.new_page()
        try:
            # This page really shows the stream; the other tests refuse it.
            set_video(False)
            page.goto(origin)
            expect(page.locator("#placeholder")).to_have_text("Video is turned off")
            assert page.locator("#stream").get_attribute("src") is None

            # The page asks the settings again while it is shown, so it notices
            # both ways without a reload.
            set_video(True)
            expect(page.locator("#placeholder")).to_be_hidden(timeout=10000)
            set_video(False)
            expect(page.locator("#placeholder")).to_have_text("Video is turned off", timeout=10000)
            assert page.locator("#stream").get_attribute("src") is None
        finally:
            browser.close()


def test_the_preview_box_follows_the_shape_of_the_recording(page: Any, origin: str) -> None:
    preview = page.locator("#preview")
    expect(preview).to_have_css("aspect-ratio", "1296 / 972")

    change = urllib.request.Request(
        f"{origin}/api/settings",
        data=b'{"recording_resolution": "1920x1080"}',
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    urllib.request.urlopen(change).close()
    page.reload()

    expect(preview).to_have_css("aspect-ratio", "1920 / 1080")


def test_the_i_of_a_group_opens_what_the_group_is_for(page: Any) -> None:
    open_from_menu(page, "/settings")
    info = page.locator('#settings button[popovertarget="help-0"]')
    box = page.locator("#help-0")

    # With a mouse it opens on hover and closes when the pointer moves away.
    expect(box).to_be_hidden()
    info.hover()
    expect(box).to_be_visible()
    expect(box).to_have_text(DESCRIPTIONS["Dispense"])
    page.hover("h1")
    expect(box).to_be_hidden()

    # A click keeps it open, also when the pointer moves away, until a click
    # anywhere else closes it.
    info.click()
    expect(box).to_be_visible()
    page.hover("h1")
    expect(box).to_be_visible()
    page.click("h1")
    expect(box).to_be_hidden()


def test_the_bar_stays_in_reach_and_says_that_the_settings_were_saved(page: Any) -> None:
    # A screen as small as an iPhone SE: the form is taller than it.
    page.set_viewport_size({"width": 375, "height": 548})
    open_from_menu(page, "/settings")
    save = page.locator("#save")
    message = page.locator("#settings-message")

    # Nothing is said before the first save, and Save is at the bottom anyway.
    expect(message).to_be_empty()
    page.evaluate("window.scrollTo(0, 0)")
    expect(save).to_be_in_viewport()

    page.fill('input[name="jpeg_quality"]', "80")
    save.click()

    expect(message).to_have_text("Settings saved")
    # What was said about the save no longer holds once a value is changed.
    page.fill('input[name="jpeg_quality"]', "81")
    expect(message).to_be_empty()

    # A click on "Settings saved" makes it go away as well.
    save.click()
    expect(message).to_have_text("Settings saved")
    message.click()
    expect(message).to_be_empty()


def test_the_system_page_sets_the_level_of_the_log_and_downloads_it(
    page: Any, origin: str, tmp_path: Path
) -> None:
    open_from_menu(page, "/system")
    expect(page).to_have_url(f"{origin}/system")
    # The version stands in the title row, and the name links to the project.
    expect(page.locator("nav")).to_contain_text(f"leckerli v{__version__}")
    expect(page.locator('nav a[href="https://github.com/lsg551/leckerli"]')).to_have_text(
        "leckerli"
    )

    # The level is saved as soon as it is chosen, and the page says so. The
    # stored level is the one the page shows when it comes again.
    page.select_option("#log-level", "debug")
    expect(page.locator("#log-level-message")).to_have_text("Saved")
    config = tmp_path / "config.json"
    assert wait_until(lambda: json.loads(config.read_text())["log_level"] == "debug")
    page.reload()
    expect(page.locator("#log-level")).to_have_value("debug")

    # The owner types how many days back the log goes. The answer is a
    # download, named after the day in UTC as the log is, and the page stays.
    page.fill("#log input", "3")
    with page.expect_download() as downloading:
        page.click("#log button")
    download = downloading.value
    assert download.suggested_filename == f"leckerli-{datetime.now(UTC):%Y-%m-%d}.log"
    assert Path(download.path()).read_bytes() == b"The log since 3 days ago"
    expect(page).to_have_url(f"{origin}/system")


def test_the_recordings_page_shows_when_a_recording_started_in_the_time_of_the_viewer(
    page: Any, tmp_path: Path
) -> None:
    page.click("#record")
    expect(page.locator("#recording")).to_be_visible()
    page.click("#record")
    # The details of a recording are written when it is complete.
    assert wait_until(lambda: bool(list((tmp_path / "recordings").glob("*.json"))))
    (details,) = (tmp_path / "recordings").glob("*.json")
    started = datetime.fromisoformat(json.loads(details.read_text())["started"])

    page.click('a[href="/recordings"]')
    summary = page.locator("#recordings-summary")
    expect(summary).to_have_text("1 video · 0/500 MB (0%)")
    # The server sends the start in UTC; the page writes it in the time zone of
    # whoever looks at it.
    expect(page.locator("#recordings time")).to_have_text(
        started.astimezone().strftime("%Y-%m-%d %H:%M")
    )
    expect(page.locator("#recordings video")).to_have_attribute(
        "poster", f"/api/recordings/poster?id={details.stem}"
    )

    # htmx asks before it deletes; the answer is yes.
    page.on("dialog", lambda dialog: dialog.accept())
    page.click('#recordings button[title="Delete"]')

    expect(summary).to_have_text("0 videos · 0/500 MB (0%)")
    expect(page.locator("#recordings")).to_have_text("No recordings yet.")


def dispense(origin: str) -> None:
    """Dispense through the API, as a program does."""
    request = urllib.request.Request(f"{origin}/api/dispense", data=b"", method="POST")
    urllib.request.urlopen(request).close()


def change_settings(origin: str, **settings: object) -> None:
    """Change settings through the API, as a program does."""
    change = urllib.request.Request(
        f"{origin}/api/settings",
        data=json.dumps(settings).encode(),
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    urllib.request.urlopen(change).close()


def test_the_logo_leads_to_the_activity_page_where_a_dispense_shows(page: Any, origin: str) -> None:
    page.click('a[aria-label="Activity"]')
    expect(page).to_have_url(f"{origin}/activity")
    graph = page.locator("#activity-graph")
    summary = page.locator("#activity-summary")

    # The last year, day by day, with nothing in it yet.
    expect(graph.locator("[role=gridcell]")).to_have_count(366)
    expect(summary).to_have_text("0 treats in the last year")

    dispense(origin)
    page.reload()
    today = datetime.now(UTC).date()
    expect(graph.locator(f'[data-date="{today.isoformat()}"]')).to_have_attribute("data-level", "1")
    expect(summary).to_have_text("1 treat in the last year")

    # A square says what it holds in a box when it is pointed at, in the
    # words of the server; the line above the graph is not touched.
    tip = page.locator("#activity-tip")
    expect(tip).to_be_hidden()
    page.hover(f'#activity-graph [data-date="{today.isoformat()}"]')
    expect(tip).to_be_visible()
    expect(tip).to_contain_text(f"1 treat on {calendar.month_name[today.month]} {today.day}")
    # The box stands above the square, inside the screen.
    square = graph.locator(f'[data-date="{today.isoformat()}"]').bounding_box()
    box = tip.bounding_box()
    assert square is not None
    assert box is not None
    assert box["y"] < square["y"]
    assert box["x"] >= 0
    expect(summary).to_have_text("1 treat in the last year")

    # The newest day is the stop of the Tab key; the arrow keys move from
    # there, a week to the left on a wide screen, and the box follows.
    page.focus(f'#activity-graph [data-date="{today.isoformat()}"]')
    page.keyboard.press("ArrowLeft")
    week_before = (today - timedelta(days=7)).isoformat()
    expect(page.locator(":focus")).to_have_attribute("data-date", week_before)
    expect(tip).to_contain_text("No treats on ")


def test_the_graph_is_turned_on_a_phone(page: Any, origin: str) -> None:
    page.set_viewport_size({"width": 375, "height": 667})
    page.goto(f"{origin}/activity")
    graph = page.locator("#activity-graph")
    expect(graph.locator("[role=gridcell]")).to_have_count(366)
    # A whole week, from its Monday on; the day that names the month now,
    # with its name; and the newest and the oldest square of the graph.
    week = graph.locator('[role="row"]:has([role="gridcell"]:nth-child(7))').last
    month = datetime.now(UTC).date().strftime("%Y-%m")
    monday, tuesday = (week.locator("[role=gridcell]").nth(number) for number in (0, 1))
    name = page.locator(f'#activity-months [data-month="{month}"]')
    named_day = graph.locator(f'[data-date="{month}-01"]')
    # The squares come in the order of time: the oldest week is the first.
    oldest, newest = (graph.locator("[role=gridcell]").nth(number) for number in (0, -1))
    weekdays = page.locator("#activity-weekdays span")

    def box(cell: Any) -> dict[str, float]:
        """Give where a part of the graph lies on the page, which it does."""
        where = cell.bounding_box()
        assert where is not None
        return cast(dict[str, float], where)

    def lies() -> tuple[dict[str, float], ...]:
        """Give where these parts of the graph lie on the page."""
        return (
            box(monday),
            box(tuesday),
            box(name),
            box(named_day),
            box(newest),
            box(oldest),
        )

    def letter(element: Any) -> str:
        """Give what a stylesheet shows in place of an element's text, if anything."""
        content = element.evaluate("(element) => getComputedStyle(element, ':before').content")
        return cast(str, content)

    def centre(box: dict[str, float]) -> float:
        """Give where the middle of a box lies across the page."""
        return box["x"] + box["width"] / 2

    def turned() -> bool:
        """Tell that the graph lies as on a phone: a week is a row, read from the top."""
        monday, tuesday, name, named_day, newest, oldest = lies()
        width = cast(int, page.viewport_size["width"])
        swatches = box(page.locator("#activity-legend > span:nth-child(2)"))
        swatch = box(page.locator('#activity-legend [data-level="2"]'))
        strip = box(graph)
        fits = cast(
            bool, page.evaluate("document.documentElement.scrollHeight <= window.innerHeight")
        )
        return (
            tuesday["y"] == monday["y"]
            and tuesday["x"] > monday["x"]
            # The oldest week is at the top and the newest at the bottom: the
            # graph reads from top to bottom in the order of time.
            and oldest["y"] < newest["y"]
            # The month name stands in the margin next to the day that names it.
            and abs(name["y"] - named_day["y"]) < 1
            and name["x"] < named_day["x"]
            # The squares are small, never larger than on a wide screen, and
            # the whole page fits the screen without scrolling.
            and 4 < monday["width"] <= 10.5
            and fits
            # The squares stand in the middle of the page (the month names to
            # their left do not count), and so does the legend, with swatches
            # the size of the squares.
            and abs(centre(strip) - width / 2) < 1
            and abs(centre(swatches) - width / 2) < 1
            and abs(swatch["width"] - monday["width"]) < 0.5
            # A column holds a letter in place of the name of the day.
            and letter(weekdays.first) == '"M"'
        )

    def upright() -> bool:
        """Tell that the graph lies as on GitHub: a week is a column."""
        monday, tuesday, name, named_day, newest, oldest = lies()
        return (
            tuesday["x"] == monday["x"]
            and tuesday["y"] > monday["y"]
            # The weeks run from left to right: the newest is on the right.
            and newest["x"] > oldest["x"]
            # The month name stands above the day that names it (within a
            # pixel: the page places it by whole pixels).
            and abs(name["x"] - named_day["x"]) < 1
            and name["y"] < named_day["y"]
            # The names of the days are back, each in the row of its weekday.
            and letter(weekdays.first) == "none"
            and all(
                weekdays.nth(day).bounding_box()["y"] < weekdays.nth(day + 2).bounding_box()["y"]
                for day in (0, 2, 4)
            )
        )

    assert wait_until(turned)

    # On a phone the arrow keys follow the rows: up goes a week back.
    tab_stop = page.locator('#activity-graph [tabindex="0"]')
    newest_date = date.fromisoformat(tab_stop.get_attribute("data-date"))
    tab_stop.focus()
    page.keyboard.press("ArrowUp")
    week_before = (newest_date - timedelta(days=7)).isoformat()
    expect(page.locator(":focus")).to_have_attribute("data-date", week_before)

    page.set_viewport_size({"width": 1280, "height": 720})
    assert wait_until(upright)


def test_a_year_chosen_in_the_dropdown_is_kept_in_the_address(page: Any, origin: str) -> None:
    last_app().activity.record(DISPENSE, at=datetime(2025, 6, 1, 12, tzinfo=UTC))
    with wait_for_htmx(page):
        page.goto(f"{origin}/activity")
    summary = page.locator("#activity-summary")
    # The treat of June 2025 lies before the last year.
    expect(summary).to_have_text("0 treats in the last year")

    page.select_option("#activity-year", "2025")

    # The graph of 2025 has every day of the year, read from its first week,
    # and the address says the year.
    expect(page).to_have_url(f"{origin}/activity?year=2025")
    expect(summary).to_have_text("1 treat in 2025")
    cells = page.locator("#activity-graph [role=gridcell]")
    expect(cells).to_have_count(365)
    # The first week is cut at New Year's Day, a Wednesday that year.
    first_week = page.locator("#activity-graph [role=row]").first
    expect(first_week.locator("[role=gridcell]")).to_have_count(5)
    expect(cells.first).to_have_attribute("data-date", "2025-01-01")
    expect(cells.last).to_have_attribute("data-date", "2025-12-31")

    # A reload shows that year again.
    page.reload()
    expect(summary).to_have_text("1 treat in 2025")
    expect(page.locator("#activity-year")).to_have_value("2025")


def test_a_failed_dispense_says_why_and_keeps_its_log_folded(
    page: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("<pwm> is not enabled")

    monkeypatch.setattr(motor, "rotate", boom)

    page.click("#dispense-button")

    # The reason is shown as text, so the name of the pin does not become markup.
    message = page.locator("#message")
    expect(message).to_contain_text("Dispensing failed: <pwm> is not enabled")
    # The log is folded: nothing of it shows until it is opened.
    log = page.locator("#message details")
    expect(log).not_to_have_attribute("open", "")
    expect(page.locator("#message pre")).to_be_hidden()
    page.click("#message summary")
    expect(page.locator("#message pre")).to_contain_text("RuntimeError: <pwm> is not enabled")


def test_restore_defaults_asks_before_it_replaces_the_stored_values(
    page: Any, origin: str, tmp_path: Path
) -> None:
    config = tmp_path / "config.json"
    deletes: list[str] = []
    page.on(
        "request",
        lambda request: deletes.append(request.url) if request.method == "DELETE" else None,
    )
    with wait_for_htmx(page):
        open_from_menu(page, "/settings")
    restore = page.locator("#restore-defaults")
    quality = page.locator('input[name="jpeg_quality"]')
    # The settings of the test are not the defaults. The answer yes stores
    # them, and the form shows them.
    page.once("dialog", lambda dialog: dialog.accept())
    restore.click()
    assert wait_until(lambda: json.loads(config.read_text()) == dataclasses.asdict(Settings()))
    expect(quality).to_have_value("90")
    # Nothing to restore while the defaults are set.
    expect(restore).to_be_disabled()

    quality.fill("80")
    with wait_for_htmx(page):
        page.click("#save")
    expect(page.locator("#settings-message")).to_have_text("Settings saved")
    expect(restore).to_be_enabled()

    # htmx asks before it sends. The answer no leaves the values as they are:
    # half a second after the click, the page has asked for nothing more.
    page.once("dialog", lambda dialog: dialog.dismiss())
    before = len(deletes)
    restore.click()
    assert not wait_until(lambda: len(deletes) > before, timeout=0.5)
    expect(quality).to_have_value("80")

    # The answer yes stores the defaults again, and nothing is left to restore
    # or to save.
    page.once("dialog", lambda dialog: dialog.accept())
    restore.click()
    assert wait_until(lambda: json.loads(config.read_text())["jpeg_quality"] == 90)
    expect(quality).to_have_value("90")
    expect(restore).to_be_disabled()
    expect(page.locator("#save")).to_be_disabled()
    # Each answer yes sent a request; the answer no sent none.
    assert deletes == [f"{origin}/api/settings"] * 2


def test_the_record_button_hides_when_recordings_by_hand_are_turned_off(
    page: Any, origin: str, tmp_path: Path
) -> None:
    change_settings(origin, recording_manual=False)
    page.reload()
    expect(page.locator("#record")).to_be_hidden()

    # Turned off while a recording runs, the button stays, so that the
    # recording can still be ended from the page.
    change_settings(origin, recording_manual=True)
    with wait_for_htmx(page):
        page.reload()
    with wait_for_htmx(page):
        page.click("#record")
    expect(page.locator("#recording")).to_be_visible()
    change_settings(origin, recording_manual=False)
    page.click("#record")

    expect(page.locator("#recording")).to_be_hidden()
    # The details of a recording are written when it is complete.
    assert wait_until(lambda: bool(list((tmp_path / "recordings").glob("*.json"))))
    # Ended: the button goes, as the switch says.
    expect(page.locator("#record")).to_be_hidden()


def test_the_label_hides_when_a_program_stopped_the_recording(page: Any, origin: str) -> None:
    page.clock.install()
    page.reload()
    expect(page.locator("#record")).to_be_enabled()

    page.click("#record")
    expect(page.locator("#recording")).to_be_visible()

    # A program ends the recording. The page is not told: the label asks the
    # server again after ten seconds at the most.
    request = urllib.request.Request(f"{origin}/api/recording", method="DELETE")
    urllib.request.urlopen(request).close()
    page.clock.run_for(11000)

    expect(page.locator("#recording")).to_be_hidden()
    expect(page.locator("#record")).to_be_enabled()


def test_the_recordings_page_says_what_stops_a_recording(
    page: Any, origin: str, tmp_path: Path
) -> None:
    change_settings(origin, recording_auto=False, recording_manual=False)
    page.goto(f"{origin}/recordings")
    # Nothing can be recorded: the page says so and shows the way to the settings.
    expect(page.locator("#recordings-status a")).to_have_attribute("href", "/settings")

    # The folder holds all it may: the page warns, and the note is gone.
    change_settings(origin, recording_manual=True)
    (tmp_path / "recordings" / "leckerli-0.1.0-20260101-000000-000000.mp4").write_bytes(
        b"x" * 1_000_000
    )
    change_settings(origin, recording_limit_mb=1)
    page.reload()

    status = page.locator("#recordings-status")
    expect(status).to_contain_text("The folder is full")
    expect(status.locator("a")).to_have_count(0)
