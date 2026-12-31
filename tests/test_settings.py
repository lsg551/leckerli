import dataclasses
import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import structlog

from leckerli.settings import (
    CHOICES,
    DESCRIPTIONS,
    FIELDS,
    ON_SYSTEM_PAGE,
    SECTIONS,
    TOGGLES,
    Settings,
    SettingsStore,
    default_config_path,
    default_recordings_dir,
)


def entry_error(logs: Sequence[Mapping[str, Any]]) -> str:
    return str(logs[0]["error"])


def test_the_groups_hold_every_setting_once() -> None:
    grouped = [name for names in SECTIONS.values() for name in names]

    # The settings of the System page are not among them: that page shows them.
    assert sorted(grouped) == sorted({*FIELDS, *TOGGLES, *CHOICES} - set(ON_SYSTEM_PAGE))


def test_the_settings_of_the_system_page_are_settings() -> None:
    assert set(ON_SYSTEM_PAGE) <= {*FIELDS, *TOGGLES, *CHOICES}


def test_every_group_says_what_it_is_for() -> None:
    assert list(DESCRIPTIONS) == list(SECTIONS)
    assert all(DESCRIPTIONS.values())


def events(logs: Sequence[Mapping[str, Any]]) -> list[str]:
    return [str(entry["event"]) for entry in logs]


def test_a_missing_file_means_the_defaults(tmp_path: Path) -> None:
    path = tmp_path / "missing" / "config.json"

    with structlog.testing.capture_logs() as logs:
        store = SettingsStore(path)

    assert store.current == Settings()
    # The log says that there was no file, where it will be, and that nothing
    # is written until a setting is saved.
    assert events(logs) == [
        "no config file, using the defaults until a setting is saved",
        "settings in use",
    ]
    assert logs[0]["path"] == str(path)
    assert not path.exists()


def test_the_log_says_that_settings_were_loaded(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"dispense_duration": 4.0}')

    with structlog.testing.capture_logs() as logs:
        store = SettingsStore(path)

    assert store.current.dispense_duration == 4.0
    assert events(logs) == ["settings loaded", "settings in use"]
    assert logs[0]["path"] == str(path)
    # At debug level the log holds every value in use.
    assert logs[1]["dispense_duration"] == 4.0


def test_an_unknown_name_in_the_file_is_skipped(tmp_path: Path) -> None:
    # A newer version wrote the file; it knows a setting this one does not.
    path = tmp_path / "config.json"
    path.write_text('{"dispense_duration": 4.0, "treats_per_day": 3}')

    with structlog.testing.capture_logs() as logs:
        store = SettingsStore(path)

    assert store.current.dispense_duration == 4.0
    assert "settings could not be read" not in events(logs)


def test_a_switched_on_setting_is_read_from_the_file(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        '{"recording_auto": true, "recording_manual": false,'
        ' "video_width": "320", "recording_resolution": "1920x1080"}'
    )

    assert SettingsStore(path).current == Settings(
        recording_auto=True,
        recording_manual=False,
        video_width="320",
        recording_resolution="1920x1080",
    )


def test_the_log_names_the_changes_and_a_new_file(tmp_path: Path) -> None:
    path = tmp_path / "new" / "config.json"
    store = SettingsStore(path)

    with structlog.testing.capture_logs() as logs:
        store.update({"dispense_duration": 4.0})
        store.update({"jpeg_quality": 80})

    saved = [entry for entry in logs if entry["event"] == "settings saved"]
    assert [entry["changed"] for entry in saved] == [["dispense_duration"], ["jpeg_quality"]]
    # The first save made the file, the second one replaced it.
    assert [entry["created"] for entry in saved] == [True, False]
    assert saved[0]["path"] == str(path)


def test_changes_are_stored_and_read_back(tmp_path: Path) -> None:
    # The folder does not exist yet, as on a fresh installation.
    path = tmp_path / "new" / "config.json"

    SettingsStore(path).update({"dispense_duration": 3.5, "jpeg_quality": "95"})

    stored = json.loads(path.read_text())
    assert stored["dispense_duration"] == 3.5
    # Text from a form becomes a number of the right type.
    assert stored["jpeg_quality"] == 95
    assert SettingsStore(path).current.dispense_duration == 3.5


def test_a_change_leaves_the_other_settings_alone(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "config.json")

    store.update({"dispense_duration": 4.0})
    settings = store.update({"jpeg_quality": 80})

    assert settings.dispense_duration == 4.0
    assert settings.jpeg_quality == 80
    assert store.current is settings


def test_an_unknown_setting_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown setting 'treats'"):
        Settings().replace({"treats": 3})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("dispense_duration", 0),
        ("dispense_speed", 1.5),
        ("camera_idle_timeout", -1),
        ("video_width", "800"),
        ("video_fps", 0),
        ("jpeg_quality", 101),
        ("recording_fps", 31),
        ("recording_bitrate", 0),
        ("recording_manual_minutes", 0),
        ("recording_limit_mb", 0),
        ("servo_pin", 1),
        ("servo_min_pulse_ms", 3),
    ],
)
def test_a_value_outside_its_limits_is_rejected(name: str, value: object) -> None:
    with pytest.raises(ValueError, match=name):
        Settings().replace({name: value})


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        pytest.param(64_000_000_000, 10_000, id="64 GB"),
        pytest.param(31_900_000_000, 5_000, id="32 GB"),
        pytest.param(30_000_000_000, 5_000, id="half a GB rounds up"),
        pytest.param(8_000_000_000, 1_000, id="8 GB rounds down"),
        pytest.param(1_000_000_000, 1_000, id="less than the minimum"),
        pytest.param(128_000_000_000, 19_000, id="128 GB stays below the cap"),
        pytest.param(2_000_000_000_000, 20_000, id="more than the cap"),
        pytest.param(None, 1_000, id="no size"),
    ],
)
def test_the_storage_limit_of_a_new_device_is_a_share_of_the_disk(
    monkeypatch: pytest.MonkeyPatch, total: int | None, expected: int
) -> None:
    def disk_usage(path: Path) -> SimpleNamespace:
        if total is None:
            raise OSError("no such device")
        return SimpleNamespace(total=total)

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)

    assert Settings().recording_limit_mb == expected


def test_the_shortest_pulse_must_be_below_the_longest_one() -> None:
    with pytest.raises(ValueError, match="servo_min_pulse_ms must be below"):
        Settings().replace({"servo_min_pulse_ms": 2.0})


@pytest.mark.parametrize(("name", "value"), [("dispense_duration", "soon"), ("jpeg_quality", "")])
def test_a_value_that_is_no_number_is_rejected(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=f"{name} must be a number"):
        Settings().replace({name: value})


@pytest.mark.parametrize(("name", "value"), [("servo_pin", 17.9), ("jpeg_quality", "90.7")])
def test_a_decimal_for_a_whole_number_setting_is_rejected(name: str, value: object) -> None:
    # Silently dropping the decimals would store a value nobody typed.
    with pytest.raises(ValueError, match=f"{name} must be a whole number"):
        Settings().replace({name: value})


def test_an_invalid_change_is_not_stored(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    store = SettingsStore(path)

    with pytest.raises(ValueError, match="dispense_duration must be between"):
        store.update({"dispense_duration": 0})

    assert store.current == Settings()
    assert not path.exists()


def test_a_corrupt_file_means_the_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"dispense_duration": ')

    with structlog.testing.capture_logs() as logs:
        store = SettingsStore(path)

    assert store.current == Settings()
    assert events(logs) == ["settings could not be read, using the defaults", "settings in use"]
    assert entry_error(logs) == "Expecting value: line 1 column 23 (char 22)"


def test_a_file_outside_the_limits_means_the_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"dispense_duration": -5}')

    with structlog.testing.capture_logs() as logs:
        assert SettingsStore(path).current == Settings()

    assert "dispense_duration must be between" in entry_error(logs)


def test_a_file_that_holds_no_object_means_the_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("[1, 2]")

    with structlog.testing.capture_logs() as logs:
        assert SettingsStore(path).current == Settings()

    assert entry_error(logs) == "the file does not hold an object"


def test_a_failed_write_keeps_the_settings_and_tells_nobody(tmp_path: Path) -> None:
    # A folder in place of the file cannot be written to.
    store = SettingsStore(tmp_path)
    heard: list[Settings] = []
    store.on_change(heard.append)

    with pytest.raises(OSError, match="Is a directory"):
        store.update({"dispense_duration": 6.0})

    assert store.current == Settings()
    assert heard == []


def test_listeners_hear_every_change(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "config.json")
    heard: list[Settings] = []
    store.on_change(heard.append)

    settings = store.update({"jpeg_quality": 70})

    assert heard == [settings]


def test_the_limits_cover_every_setting() -> None:
    assert set(FIELDS) | set(TOGGLES) | set(CHOICES) == {
        field.name for field in dataclasses.fields(Settings)
    }


def test_the_live_picture_keeps_the_shape_of_the_recording() -> None:
    wide = Settings().replace({"video_width": "960", "recording_resolution": "1920x1080"})
    tall = Settings().replace({"video_width": "1280"})

    assert wide.video_size == (960, 540)
    assert tall.video_size == (1280, 960)


def test_the_live_stream_cannot_be_faster_than_the_camera() -> None:
    # Equal is allowed; above the camera is not.
    settings = Settings().replace({"video_fps": 30})

    assert settings.video_fps == settings.recording_fps == 30
    with pytest.raises(ValueError, match="video_fps must not be above recording_fps"):
        Settings().replace({"recording_fps": 4})


@pytest.mark.parametrize(
    ("value", "expected"),
    [("on", True), ("off", False), (True, True), (False, False)],
)
def test_a_setting_is_switched_by_text_or_boolean(value: object, expected: bool) -> None:
    assert Settings().replace({"recording_auto": value}).recording_auto is expected


def test_a_setting_that_is_neither_on_nor_off_is_rejected(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "config.json")

    with pytest.raises(ValueError, match="recording_manual must be on or off, not 'maybe'"):
        store.update({"recording_manual": "maybe"})

    assert store.current.recording_manual is True


@pytest.mark.parametrize(
    ("default", "variable", "xdg_home", "xdg_path", "home_path"),
    [
        (
            default_config_path,
            "XDG_CONFIG_HOME",
            "/xdg/config",
            "/xdg/config/leckerli/config.json",
            "/home/pi/.config/leckerli/config.json",
        ),
        (
            default_recordings_dir,
            "XDG_DATA_HOME",
            "/xdg/data",
            "/xdg/data/leckerli/recordings",
            "/home/pi/.local/share/leckerli/recordings",
        ),
    ],
    ids=["config file", "recordings"],
)
def test_the_default_folder_follows_the_xdg_variable_or_the_home_folder(
    monkeypatch: pytest.MonkeyPatch,
    default: Callable[[], Path],
    variable: str,
    xdg_home: str,
    xdg_path: str,
    home_path: str,
) -> None:
    monkeypatch.setenv("HOME", "/home/pi")

    # The folder the XDG variable names, when it is an absolute path.
    monkeypatch.setenv(variable, xdg_home)
    assert default() == Path(xdg_path)
    # Otherwise the folder in the home directory: without the variable, or
    # with an empty or a relative one, as the specification requires.
    for value in (None, "", "relative/folder"):
        if value is None:
            monkeypatch.delenv(variable, raising=False)
        else:
            monkeypatch.setenv(variable, value)
        assert default() == Path(home_path)
