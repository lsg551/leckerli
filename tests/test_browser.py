"""The pages in a real browser.

The other tests look at what the server sends. Only a browser can show that
a page does something with it: htmx putting the answers on the page, and the
scripts of the pages. These tests need Playwright and its Firefox
(`just test-browser`); without them they are skipped.
"""

from __future__ import annotations

import json
import time
import urllib.request
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from leckerli import __version__
from leckerli.lib import motor
from leckerli.settings import DESCRIPTIONS
from tests.helpers import FakeJpegSource, start_server, wait_until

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
    page expect. Its default is a share of the disk of the computer.
    """
    monkeypatch.setattr(motor, "rotate", lambda *args, **kwargs: None)
    settings = '{"camera_idle_timeout": 0.2, "recording_limit_mb": 500}'
    return f"http://localhost:{start_server(FakeJpegSource(), tmp_path, settings)}"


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
        page.goto(origin)
        yield page
        browser.close()


def test_the_round_button_starts_and_stops_a_recording(page: Any) -> None:
    # The version is on the settings page, not here.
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
    page.click('a[aria-label="Settings"]')
    # The version stands in the title row, and the name links to the project.
    expect(page.locator("nav")).to_contain_text(f"leckerli v{__version__}")
    expect(page.locator('nav a[href="https://github.com/lsg551/leckerli"]')).to_have_text(
        "leckerli"
    )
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
    page.click('a[aria-label="Settings"]')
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
    page.click('a[aria-label="Settings"]')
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
    page.click('a[aria-label="Settings"]')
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
