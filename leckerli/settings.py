"""The settings of the device: what its owner tunes on the web page.

The values are stored in a JSON file that only the server writes, so there is
one editor (the page, or a program through the JSON API) and no rule is needed
for which of two sources wins. The server reads the file at startup.

Everything in the settings takes effect while the server runs. What needs a
restart, such as the address and the port, stays on the command line.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import get_type_hints

import structlog

from .lib.files import atomic_write_text

log = structlog.get_logger(__name__)

# name of the setting -> (label on the page, lowest and highest allowed value).
# `Settings` checks the values against these limits, and the inputs of the page
# show them. The label stands below the title of its group (see `SECTIONS`), so
# it does not repeat that title.
FIELDS: dict[str, tuple[str, float, float]] = {
    "dispense_duration": ("Duration (seconds)", 0.1, 60.0),
    "dispense_speed": ("Speed (-1 to 1)", -1.0, 1.0),
    "camera_idle_timeout": ("Idle timeout (seconds)", 0.0, 3600.0),
    "video_fps": ("Frame rate (1-30)", 1.0, 30.0),
    "jpeg_quality": ("JPEG quality (1-100)", 1.0, 100.0),
    # How long the camera keeps recording after a dispense.
    "recording_after": ("Auto-recording duration (seconds)", 0.0, 600.0),
    "recording_fps": ("Frame rate (1-30)", 1.0, 30.0),
    "recording_bitrate": ("Encoding bitrate (Mbit/s)", 0.5, 20.0),
    "recording_manual_minutes": ("Timeout for manual recordings (minutes)", 0.1, 60.0),
    "recording_limit_mb": ("Storage limit (MB)", 1.0, 1_000_000.0),
    "servo_pin": ("GPIO pin", 2.0, 27.0),
    "servo_min_pulse_ms": ("Shortest pulse (ms)", 0.3, 2.5),
    "servo_max_pulse_ms": ("Longest pulse (ms)", 1.0, 3.0),
}

# The settings that are switched on or off: name -> the label on the page.
# They have no limits. `Settings.replace` takes a boolean, or the "on" or "off"
# that a form sends.
TOGGLES: dict[str, str] = {
    "video_enabled": "Live video",
    "recording_auto": "Record dispenses automatically",
    "recording_manual": "Enable manual recordings",
}

# The settings with a fixed set of values: name -> (label, value -> text).
# `Settings` checks the values against these, and the page shows a select.
# The options of the live resolution are its widths; the page shows the height
# that goes with the recording resolution next to each width.
CHOICES: dict[str, tuple[str, dict[str, str]]] = {
    "video_width": (
        "Resolution",
        {
            "320": "320",
            "640": "640",
            "960": "960",
            "1280": "1280",
        },
    ),
    "recording_resolution": (
        "Resolution",
        {
            "1280x720": "1280 x 720",
            "1296x972": "1296 x 972",
            "1920x1080": "1920 x 1080",
        },
    ),
    "log_level": (
        "Log level",
        {
            "critical": "Critical",
            "error": "Error",
            "warning": "Warning",
            "info": "Info",
            "debug": "Debug",
        },
    ),
}

# The groups of the settings on the page: title -> the settings in the group.
SECTIONS: dict[str, tuple[str, ...]] = {
    "Dispense": ("dispense_duration", "dispense_speed"),
    "Camera": (
        "video_enabled",
        "camera_idle_timeout",
        "video_width",
        "video_fps",
        "jpeg_quality",
    ),
    "Recording": (
        "recording_auto",
        "recording_after",
        "recording_resolution",
        "recording_fps",
        "recording_bitrate",
        "recording_manual",
        "recording_manual_minutes",
        "recording_limit_mb",
    ),
    "Servo": ("servo_pin", "servo_min_pulse_ms", "servo_max_pulse_ms"),
}

# The settings the System page shows instead of a group of the settings page:
# they belong to the device as a whole, next to what that page downloads.
ON_SYSTEM_PAGE: tuple[str, ...] = ("log_level",)

# What the "i" next to the title of a group says about it: title -> the text.
DESCRIPTIONS: dict[str, str] = {
    "Dispense": (
        'Configure what happens when you press "Dispense".\n\n'
        "A negative speed turns the auger the other way round."
    ),
    "Camera": (
        "Video live feed on the landing page.\n\n"
        "The camera serves MJPEG as a live video feed. It is only active while"
        " somebody is watching or a recording runs, and turns off after the timeout.\n\n"
        "A smaller picture, a lower frame rate and a lower JPEG quality consume less"
        " network bandwidth. The live feed is separate from recording: reduced"
        " live feed quality prevents lags, but recordings are still high quality."
    ),
    "Recording": (
        "The live feed can be recorded manually or automatically on dispense.\n\n"
        '"Record dispenses automatically" saves every dispense plus the configured'
        ' seconds after. "Enable manual recordings" allows to start and stop'
        " recordings with the press of a button (up to the configured timeout).\n\n"
        "Resolution, FPS and encoding bitrate configure quality of the recording"
        " and are independent of the live feed."
    ),
    "Servo": (
        "Configure the motor that turns the auger and pushes out treats. Change"
        " these values with caution and only if the auger does not move correctly.\n\n"
        "The pin is the GPIO number on the Raspberry Pi that the servo is"
        " connected to. The two pulse widths are the signals for full speed in"
        " each direction, and they differ between servo models (see Troubleshooting"
        " in the docs)."
    ),
}


def _xdg_home(variable: str, fallback: str) -> str:
    """Give an XDG folder: `$XDG_*` when it is an absolute path, else `fallback`."""
    folder = os.environ.get(variable)
    # An empty or relative path is ignored, as the specification requires.
    return fallback if folder is None or not os.path.isabs(folder) else folder


def default_config_path() -> Path:
    """Tell where the config file is kept when no path is given.

    The folder follows the XDG Base Directory specification: `$XDG_CONFIG_HOME`
    when it is an absolute path, otherwise `~/.config`.

    Returns:
        The path of the config file.
    """
    config_home = _xdg_home("XDG_CONFIG_HOME", os.path.join(Path.home(), ".config"))
    return Path(config_home) / "leckerli" / "config.json"


def default_data_dir() -> Path:
    """Tell where the device keeps what it writes while it runs.

    This is where the activity log is (`activity.jsonl`, see `activity.py`)
    and where the recordings are kept by default. The folder follows the XDG
    Base Directory specification: `$XDG_DATA_HOME` when it is an absolute
    path, otherwise `~/.local/share`.

    Returns:
        The data folder of the device.
    """
    data_home = _xdg_home("XDG_DATA_HOME", os.path.join(Path.home(), ".local", "share"))
    return Path(data_home) / "leckerli"


def default_recordings_dir() -> Path:
    """Tell where the recordings are kept when no folder is given.

    The folder is `recordings` in the data folder of the device; see
    `default_data_dir`.

    Returns:
        The folder of the recordings.
    """
    return default_data_dir() / "recordings"


# The storage limit of a new device: this share of the disk of the home folder,
# which on the Pi is the card the recordings are stored on, rounded to whole
# GB. It is at least `_LIMIT_MIN_MB` and at most `_LIMIT_MAX_MB`: on a large
# disk, 15 % is more video than anyone wants to look through.
_LIMIT_SHARE = 0.15
_LIMIT_MIN_MB = 1_000
_LIMIT_MAX_MB = 20_000


def _default_limit_mb() -> int:
    """Give the storage limit that a new device starts with, in MB.

    Returns:
        The share of the disk of the home folder, rounded to whole GB, but
        between `_LIMIT_MIN_MB` and `_LIMIT_MAX_MB`. A disk whose size cannot be
        read gives `_LIMIT_MIN_MB`.
    """
    try:
        total = shutil.disk_usage(Path.home()).total
    except OSError:
        return _LIMIT_MIN_MB
    share = int(total * _LIMIT_SHARE) // 1_000_000
    # To the nearest GB, so that the page shows a round number; half rounds up.
    return max(_LIMIT_MIN_MB, min((share + 500) // 1_000 * 1_000, _LIMIT_MAX_MB))


def video_size_for(width: int, recording_resolution: str) -> tuple[int, int]:
    """Give the size of the live picture for a width and a recording resolution.

    The live picture keeps the shape of the recording: its height is the width
    scaled by the ratio of the recording resolution, rounded half up and made
    even. The settings page calculates the same height for its options.

    Args:
        width: The width of the live picture.
        recording_resolution: The recording resolution, such as "1296x972".

    Returns:
        The width and the height of the live picture.
    """
    recording_width, recording_height = (int(part) for part in recording_resolution.split("x"))
    # Half up, not Python's default to the nearest even number, so that the
    # settings page can calculate the same height in JavaScript.
    height = int(width * recording_height / recording_width + 0.5)
    return width, max(2, height - height % 2)


@dataclasses.dataclass(frozen=True, slots=True)
class Settings:
    """The settings, with the values a new device starts with.

    Pulse widths are in milliseconds, as servo data sheets give them; gpiozero
    gets seconds.
    """

    dispense_duration: float = 2.0
    dispense_speed: float = 1.0
    video_enabled: bool = True
    camera_idle_timeout: float = 15.0
    video_width: str = "640"
    video_fps: int = 5
    jpeg_quality: int = 90
    recording_auto: bool = False
    recording_resolution: str = "1296x972"
    recording_fps: int = 30
    recording_bitrate: float = 4.0
    recording_manual: bool = True
    recording_after: float = 60.0
    recording_manual_minutes: float = 5.0
    recording_limit_mb: int = dataclasses.field(default_factory=_default_limit_mb)
    servo_pin: int = 18
    servo_min_pulse_ms: float = 1.0
    servo_max_pulse_ms: float = 2.0
    log_level: str = "info"

    def __post_init__(self) -> None:
        """Check every value against its limits.

        Raises:
            ValueError: If a value is outside its limits.
        """
        for name, (_, low, high) in FIELDS.items():
            value = getattr(self, name)
            if not low <= value <= high:
                raise ValueError(f"{name} must be between {low:g} and {high:g}, not {value:g}")
        for name, (_, options) in CHOICES.items():
            value = getattr(self, name)
            if not isinstance(value, str) or value not in options:
                raise ValueError(f"{name} must be one of {', '.join(options)}, not {value!r}")
        if self.video_fps > self.recording_fps:
            raise ValueError("video_fps must not be above recording_fps")
        if self.servo_min_pulse_ms >= self.servo_max_pulse_ms:
            raise ValueError("servo_min_pulse_ms must be below servo_max_pulse_ms")

    @property
    def video_size(self) -> tuple[int, int]:
        """The size of the live picture.

        The width is the setting; the height follows the recording resolution, so
        the live picture has the same shape as a recording.
        """
        return video_size_for(int(self.video_width), self.recording_resolution)

    def replace(self, changes: Mapping[str, object]) -> Settings:
        """Return the settings with `changes` applied over them.

        Args:
            changes: The settings to change, by name. A value may be a number,
                a boolean, one of the fixed values of a choice, or the text a
                form sends.

        Returns:
            A new `Settings`.

        Raises:
            ValueError: If a name is not a setting, a value is not a number,
                "on" or "off" or one of the choices, a whole-number setting
                gets a decimal, or a value is outside its limits.
        """
        values: dict[str, object] = {}
        types = get_type_hints(self)
        for name, value in changes.items():
            if name in TOGGLES:
                # A form leaves an unticked box out, so the page sends "off"
                # itself; a program sends true or false.
                if isinstance(value, bool):
                    values[name] = value
                elif value in ("on", "off"):
                    values[name] = value == "on"
                else:
                    raise ValueError(f"{name} must be on or off, not {value!r}")
                continue
            if name in CHOICES:
                _, options = CHOICES[name]
                if not isinstance(value, str) or value not in options:
                    raise ValueError(f"{name} must be one of {', '.join(options)}, not {value!r}")
                values[name] = value
                continue
            if name not in FIELDS:
                raise ValueError(f"unknown setting {name!r}")
            try:
                # Everything goes through `str`, so that a value that is no
                # number (null, true, a list) fails with ValueError and is
                # answered with 400. `float(None)` raises TypeError instead,
                # which the server does not catch.
                number = float(str(value))
            except ValueError as error:
                raise ValueError(f"{name} must be a number, not {value!r}") from error
            if types[name] is int and not number.is_integer():
                raise ValueError(f"{name} must be a whole number, not {value!r}")
            values[name] = types[name](number)
        return dataclasses.replace(self, **values)


class SettingsStore:
    """The settings of one running server, kept in a file."""

    def __init__(self, path: Path) -> None:
        """Read the settings from `path`, or start with the defaults.

        A file that is missing means the defaults. One that cannot be read or
        holds invalid values means the defaults too, and an error in the log:
        the service must start, and the page can save new settings.

        Args:
            path: The config file.
        """
        self.path = path
        self._lock = threading.Lock()
        self._listeners: list[Callable[[Settings], None]] = []
        self.current = self._read()

    def _read(self) -> Settings:
        """Read the config file, or use the defaults.

        The log says at INFO whether the settings were loaded, and at DEBUG
        which values are in use.

        Returns:
            The settings to start with.
        """
        try:
            data: object = json.loads(self.path.read_text())
            if not isinstance(data, dict):
                raise ValueError("the file does not hold an object")
            # A newer version may have written a name this one does not know.
            # The other settings are kept.
            known = {
                name: value
                for name, value in data.items()
                if name in FIELDS or name in TOGGLES or name in CHOICES
            }
            settings = Settings().replace(known)
        except FileNotFoundError:
            # Nothing is written now: the file is made when a setting is saved.
            log.info(
                "no config file, using the defaults until a setting is saved",
                path=str(self.path),
            )
            settings = Settings()
        except (OSError, ValueError) as error:
            log.error(
                "settings could not be read, using the defaults",
                path=str(self.path),
                error=str(error),
            )
            settings = Settings()
        else:
            log.info("settings loaded", path=str(self.path))

        log.debug("settings in use", **dataclasses.asdict(settings))
        return settings

    def update(self, changes: Mapping[str, object]) -> Settings:
        """Change settings, store them and tell the listeners.

        The log says at INFO which settings changed and whether the file was
        created, and at DEBUG which values are in use.

        Args:
            changes: The settings to change; see `Settings.replace`.

        Returns:
            The settings after the change.

        Raises:
            ValueError: If a change is not allowed. Nothing is stored then.
            OSError: If the file cannot be written. The settings stay as they
                were.
        """
        with self._lock:
            current = self.current.replace(changes)
            created = not self.path.exists()
            self._write(current)
            self.current = current

        log.info(
            "settings saved",
            changed=sorted(changes),
            created=created,
            path=str(self.path),
        )
        log.debug("settings in use", **dataclasses.asdict(current))

        for listener in self._listeners:
            listener(current)
        return current

    def _write(self, settings: Settings) -> None:
        atomic_write_text(self.path, json.dumps(dataclasses.asdict(settings), indent=2) + "\n")

    def on_change(self, listener: Callable[[Settings], None]) -> None:
        """Call `listener` with the settings after every change."""
        self._listeners.append(listener)
