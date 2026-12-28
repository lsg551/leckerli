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
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import get_type_hints

import structlog

log = structlog.get_logger(__name__)

# name of the setting -> (label on the page, lowest and highest allowed value).
# `Settings` checks the values against these limits, and the inputs of the page
# show them. The label stands below the title of its group (see `SECTIONS`), so
# it does not repeat that title.
FIELDS: dict[str, tuple[str, float, float]] = {
    "dispense_duration": ("Duration (seconds)", 0.1, 60.0),
    "dispense_speed": ("Speed (-1 to 1)", -1.0, 1.0),
    "camera_idle_timeout": ("Stops after (seconds without a viewer)", 0.0, 3600.0),
    "jpeg_quality": ("Picture quality (1 to 100)", 1.0, 100.0),
    "servo_pin": ("GPIO pin", 2.0, 27.0),
    "servo_min_pulse_ms": ("Shortest pulse (ms)", 0.3, 2.5),
    "servo_max_pulse_ms": ("Longest pulse (ms)", 1.0, 3.0),
}

# The groups of the settings on the page: title -> the settings in the group.
SECTIONS: dict[str, tuple[str, ...]] = {
    "Dispense": ("dispense_duration", "dispense_speed"),
    "Camera": ("camera_idle_timeout", "jpeg_quality"),
    "Servo": ("servo_pin", "servo_min_pulse_ms", "servo_max_pulse_ms"),
}


def default_config_path() -> Path:
    """Tell where the config file is kept when no path is given.

    The folder follows the XDG Base Directory specification: `$XDG_CONFIG_HOME`
    when it is an absolute path, otherwise `~/.config`.

    Returns:
        The path of the config file.
    """
    config_home = os.environ.get("XDG_CONFIG_HOME")
    # An empty or relative path is ignored, as the specification requires.
    if config_home is None or not os.path.isabs(config_home):
        config_home = os.path.join(Path.home(), ".config")
    return Path(config_home) / "leckerli" / "config.json"


@dataclasses.dataclass(frozen=True, slots=True)
class Settings:
    """The settings, with the values a new device starts with.

    Pulse widths are in milliseconds, as servo data sheets give them; gpiozero
    gets seconds.
    """

    dispense_duration: float = 2.0
    dispense_speed: float = 1.0
    camera_idle_timeout: float = 15.0
    jpeg_quality: int = 90
    servo_pin: int = 18
    servo_min_pulse_ms: float = 1.0
    servo_max_pulse_ms: float = 2.0

    def __post_init__(self) -> None:
        """Check every value against its limits.

        Raises:
            ValueError: If a value is outside its limits.
        """
        for name, (_, low, high) in FIELDS.items():
            value = getattr(self, name)
            if not low <= value <= high:
                raise ValueError(f"{name} must be between {low:g} and {high:g}, not {value:g}")
        if self.servo_min_pulse_ms >= self.servo_max_pulse_ms:
            raise ValueError("servo_min_pulse_ms must be below servo_max_pulse_ms")

    def replace(self, changes: Mapping[str, object]) -> Settings:
        """Return the settings with `changes` applied over them.

        Args:
            changes: The settings to change, by name. A value may be a number or
                the text a form sends.

        Returns:
            A new `Settings`.

        Raises:
            ValueError: If a name is not a setting, a value is not a number, a
                whole-number setting gets a decimal or a value is outside its
                limits.
        """
        values: dict[str, object] = {}
        types = get_type_hints(self)
        for name, value in changes.items():
            if name not in FIELDS:
                raise ValueError(f"unknown setting {name!r}")
            try:
                # Through the text: a number and the text of a form both become
                # a number this way, and anything else does not.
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
            known = {name: value for name, value in data.items() if name in FIELDS}
            settings = Settings().replace(known)
        except FileNotFoundError:
            log.info("no config file yet, starting with the defaults", path=str(self.path))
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
        # The new settings are written to a second file and then moved into
        # place, so that a power cut leaves the old or the new ones, never half.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(dataclasses.asdict(settings), indent=2) + "\n")
        os.replace(temporary, self.path)

    def on_change(self, listener: Callable[[Settings], None]) -> None:
        """Call `listener` with the settings after every change."""
        self._listeners.append(listener)
