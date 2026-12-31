"""Install and remove the leckerli systemd unit, the login banner and the link on the PATH.

Both files ship inside the package (``leckerli/data/``) with placeholders.
They are rendered from the interpreter that is currently running, so the
installed unit always points at the venv that contains leckerli -- no
hardcoded paths.

The journal of systemd is the log of the service; `Journal` reads it for
the web page.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import override

import structlog

from . import __version__

log = structlog.get_logger(__name__)

UNIT_NAME = "leckerli.service"
UNIT_PATH = Path("/etc/systemd/system") / UNIT_NAME
MOTD_PATH = Path("/etc/update-motd.d/01-leckerli")
# The link that makes `leckerli` runnable by name.
LINK_PATH = Path("/usr/local/bin/leckerli")
# Where the service keeps its config file. The folder is made when the first
# setting is saved. Removing the service leaves the file: it holds the settings
# of the user.
CONFIG_PATH = Path("/etc/leckerli/config.json")
# Where the service keeps what the device writes while it runs, such as the
# activity log (leckerli/activity.py). On the command line that goes to the
# XDG data folder of the user, but the service runs as root, whose folder
# under /root the user of the Pi cannot read. The server makes the folder.
DATA_DIR = Path("/var/lib/leckerli")
# Where the service keeps its recordings, in that folder.
RECORDINGS_DIR = DATA_DIR / "recordings"
# The folder that makes journald keep the journal on the card instead of in
# RAM. Debian leaves it out, and the installer makes it (`_keep_journal`).
# Removing the service leaves it alone, and the journal with it.
JOURNAL_DIR = Path("/var/log/journal")
SERVICE_ARGS = (
    "serve",
    "--camera",
    "--config",
    str(CONFIG_PATH),
    "--data-dir",
    str(DATA_DIR),
    "--recordings-dir",
    str(RECORDINGS_DIR),
)


def _leckerli_executable() -> str:
    """Find the leckerli console script of the running interpreter.

    Returns:
        The path of the script.

    Raises:
        RuntimeError: If the script cannot be found.
    """
    sibling = Path(sys.executable).parent / "leckerli"
    if sibling.exists():
        return str(sibling)

    found = shutil.which("leckerli")
    if found is not None:
        return found

    raise RuntimeError("could not locate the leckerli executable")


def _render(name: str, **values: str) -> str:
    """Fill the `{placeholders}` of a package data file.

    Args:
        name: The file name inside `leckerli/data`.
        **values: The placeholder names without braces and their replacements.

    Returns:
        The rendered text.
    """
    text = files("leckerli").joinpath("data", name).read_text()
    for key, value in values.items():
        text = text.replace(f"{{{key}}}", value)
    return text


def _render_unit() -> str:
    exec_start = " ".join((_leckerli_executable(), *SERVICE_ARGS))
    return _render("leckerli.service", exec_start=exec_start)


def _render_motd() -> str:
    return _render("motd", leckerli=_leckerli_executable())


def _require_root(action: str) -> None:
    if os.geteuid() != 0:
        raise RuntimeError(f"{action} requires root (try: sudo leckerli service ...)")


def _systemctl(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ("systemctl", *args),
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"systemctl {' '.join(args)} failed: {result.stderr.strip()}")
    return result


def _link_on_path() -> None:
    """Link the leckerli command into /usr/local/bin, so it runs by its name.

    An existing link is replaced. A file in its place is left alone, because it
    could belong to the user; that is reported as a warning, since the service
    runs without the link.
    """
    if LINK_PATH.exists() and not LINK_PATH.is_symlink():
        log.warning(
            "leckerli is not on the PATH",
            reason=f"{LINK_PATH} is not a link; move it away and run the installer again",
        )
        return
    LINK_PATH.unlink(missing_ok=True)
    LINK_PATH.symlink_to(_leckerli_executable())


def _warn_without_hardware_watchdog() -> None:
    """Warn when the hardware watchdog of the system is off.

    Raspberry Pi OS turns it on by default: systemd resets the Pi when the
    kernel stops running, so a Pi that hangs starts again by itself. The check
    changes nothing of the system. A warning is logged only when systemd
    answers that the watchdog is off. Any other answer, or none, stays
    silent, because a normal installation must not log.
    """
    answer = _systemctl("show", "--property=RuntimeWatchdogUSec", check=False)
    setting = answer.stdout.strip().partition("=")[2]
    if setting in {"0", "infinity", "off"}:
        log.warning(
            "the hardware watchdog of the system is off",
            consequence="a Pi that hangs will not start again by itself",
            see="docs/troubleshooting.md, The Pi froze",
        )


def _keep_journal() -> None:
    """Keep the journal on the card, so that it survives a power cut.

    journald keeps the journal in RAM for as long as /var/log/journal does not
    exist. The folder is made here, then journald is asked to flush: it moves
    the journal of this boot onto the card and writes there from now on,
    rather than only from its next start on. The rules that systemd applies
    to the folder at every boot (its owner, and who may read it without being
    root) are applied as well, so that the folder is right away as it is
    after a reboot. The size of the journal is left to journald. An
    installation that finds the folder changes nothing.
    """
    if JOURNAL_DIR.exists():
        return
    JOURNAL_DIR.mkdir(mode=0o2755)
    for command in (
        ("journalctl", "--flush"),
        ("systemd-tmpfiles", "--create", f"--prefix={JOURNAL_DIR}"),
    ):
        # A command that is not installed raises OSError. The installer then
        # leaves out what the command would do; the journal is kept all the same.
        with contextlib.suppress(OSError):
            subprocess.run(command, capture_output=True, check=False)


class Journal:
    """The log of the service, as the journal of systemd keeps it.

    Only a server that systemd started writes to the journal. Started by
    hand, the log goes to the terminal.
    """

    def __init__(self, unit: str = UNIT_NAME) -> None:
        """Take the unit whose log is read, which is the service."""
        self.unit = unit

    def read(self, days: int | None = None) -> bytes:
        """Give the lines of the journal of the unit, the oldest first.

        The lines of systemd about the unit are in them as well, such as the
        restart after a watchdog timeout. The time of each line is in UTC.

        Args:
            days: How many days back the log goes, or None for all of it.

        Returns:
            The output of `journalctl`, as a file to download.

        Raises:
            OSError: When `journalctl` is missing or cannot run.
            RuntimeError: When `journalctl` reports an error.
        """
        since = () if days is None else (f"--since={days} days ago",)
        result = subprocess.run(
            (
                "journalctl",
                f"--unit={self.unit}",
                *since,
                "--no-pager",
                "--output=short-iso",
                "--utc",
            ),
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            reason = result.stderr.decode(errors="replace").strip()
            raise RuntimeError(reason or f"journalctl exited with status {result.returncode}")
        return result.stdout


# The lines of the sample of `MockJournal`: how many days ago a line lies, the
# logger that wrote it ("systemd" for a line of systemd), the event and the
# rest of its fields. Three days ago the service started and the camera ran;
# an hour ago a viewer was there while a dispense was recorded.
_SAMPLE: tuple[tuple[float, str, str, dict[str, object]], ...] = (
    (3, "systemd", "Started leckerli.service.", {}),
    (3, "cli", "starting leckerli", {"version": __version__, "camera": True, "mock_servo": False}),
    (3, "lib.camera", "camera started", {}),
    (
        3,
        "watchdog",
        "memory peak",
        {"rss_mb": 85, "cgroup_mb": 121, "anon_mb": 74, "available_mb": 310, "cgroup_peak_mb": 121},
    ),
    (3, "server.stream", "camera idle, stopping stream", {}),
    (3, "lib.camera", "camera stopped", {}),
    (0.06, "server.api", "video client connected", {"client": "phone:53124"}),
    (
        0.05,
        "server.recorder",
        "recording started",
        {
            "kind": "dispense",
            "path": "/var/lib/leckerli/recordings/leckerli-0.1.0-20261228-130500-000000.mp4.part",
        },
    ),
    (0.05, "server.api", "dispensed a treat", {}),
    (
        0.02,
        "server.api",
        "video client disconnected",
        {"client": "phone:53124", "frames": 412, "seconds": 82.4},
    ),
)


def _sample_line(at: datetime, logger: str, event: str, fields: dict[str, object]) -> str:
    """Give one line of the sample of `MockJournal`, as `journalctl` prints it."""
    stamp = f"{at:%Y-%m-%dT%H:%M:%S}+00:00"
    if logger == "systemd":
        return f"{stamp} {socket.gethostname()} systemd[1]: {event}\n"
    record = {
        "event": event,
        "level": "info",
        "logger": f"leckerli.{logger}",
        "timestamp": f"{at:%Y-%m-%dT%H:%M:%S}Z",
        **fields,
    }
    process = f"leckerli[{os.getpid()}]"
    return f"{stamp} {socket.gethostname()} {process}: {json.dumps(record, sort_keys=True)}\n"


class MockJournal(Journal):
    """A journal for a computer without systemd: a few lines like those of a Pi.

    So that the System page has a log to download where the server is started
    by hand (`leckerli serve --mock-log`).
    """

    @override
    def read(self, days: int | None = None) -> bytes:
        """Give the lines of the sample, the oldest first.

        Lines that lie further back than `days` are left out, as on a device.
        """
        now = datetime.now(UTC).replace(microsecond=0)
        lines = [
            _sample_line(now - timedelta(days=ago), logger, event, fields)
            for ago, logger, event, fields in _SAMPLE
            if days is None or ago <= days
        ]
        return "".join(lines).encode()


def install() -> None:
    """Set the service up: unit, login banner, link on the PATH, and start the unit.

    Raises:
        RuntimeError: If not run as root, or if `systemctl` fails.
    """
    _require_root("installing the service")
    UNIT_PATH.write_text(_render_unit())

    _warn_without_hardware_watchdog()
    _keep_journal()
    _systemctl("daemon-reload")
    # `enable --now` leaves a running service alone, so an update would keep
    # the old code running. `restart` also starts a stopped service.
    _systemctl("enable", UNIT_NAME)
    _systemctl("restart", UNIT_NAME)

    # The banner and the link come last: a system without /etc/update-motd.d
    # or /usr/local/bin would fail here, and that must not leave the service
    # disabled.
    MOTD_PATH.write_text(_render_motd())
    MOTD_PATH.chmod(0o755)
    _link_on_path()


def uninstall() -> None:
    """Remove the unit, the login banner and the link on the PATH.

    The config file, the data folder with the activity log and the recordings
    stay: they belong to the user. So does the journal on the card: removing
    the service must not erase the log of the system. Idempotent.

    Raises:
        RuntimeError: If not run as root, or if `systemctl daemon-reload` fails.
    """
    _require_root("removing the service")

    MOTD_PATH.unlink(missing_ok=True)
    # Only a link goes: a file of that name is not ours.
    if LINK_PATH.is_symlink():
        LINK_PATH.unlink()

    if not UNIT_PATH.exists():
        return

    # Best effort: the unit may not be loaded or enabled, but the file still
    # has to go.
    _systemctl("disable", "--now", UNIT_NAME, check=False)
    UNIT_PATH.unlink(missing_ok=True)
    _systemctl("daemon-reload")
    _systemctl("reset-failed", UNIT_NAME, check=False)


def dispatch(action: str) -> None:
    """Run a service action.

    Args:
        action: "install" or "uninstall".

    Raises:
        KeyError: For any other word.
    """
    {"install": install, "uninstall": uninstall}[action]()
