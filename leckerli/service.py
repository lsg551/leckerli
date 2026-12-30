"""Install and remove the leckerli systemd unit, the login banner and the link on the PATH.

Both files ship inside the package (``leckerli/data/``) with placeholders.
They are rendered from the interpreter that is currently running, so the
installed unit always points at the venv that contains leckerli -- no
hardcoded paths.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

import structlog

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
