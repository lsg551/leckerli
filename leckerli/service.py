"""Install and remove the leckerli systemd unit and the login banner.

Both files ship inside the package (``leckerli/data/``) with placeholders.
They are rendered from the interpreter that is currently running, so the
installed unit always points at the venv that contains leckerli -- no
hardcoded paths.
"""

from __future__ import annotations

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
SERVICE_ARGS = ("serve", "--camera")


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


def install() -> None:
    """Render the unit and the login banner, then enable and start the unit.

    Must run as root.
    """
    _require_root("installing the service")
    UNIT_PATH.write_text(_render_unit())

    _systemctl("daemon-reload")
    # `enable --now` leaves a running service alone, so an update would keep
    # the old code running. `restart` also starts a stopped service.
    _systemctl("enable", UNIT_NAME)
    _systemctl("restart", UNIT_NAME)

    # The banner comes last: a system without /etc/update-motd.d would fail
    # here, and that must not leave the service disabled.
    MOTD_PATH.write_text(_render_motd())
    MOTD_PATH.chmod(0o755)
    log.info("service installed", unit=str(UNIT_PATH))


def uninstall() -> None:
    """Disable and delete the unit and the login banner. Idempotent; must run as root."""
    _require_root("removing the service")

    MOTD_PATH.unlink(missing_ok=True)

    if not UNIT_PATH.exists():
        log.info("service not installed", unit=str(UNIT_PATH))
        return

    # Best effort: the unit may not be loaded or enabled, but the file still
    # has to go.
    _systemctl("disable", "--now", UNIT_NAME, check=False)
    UNIT_PATH.unlink(missing_ok=True)
    _systemctl("daemon-reload")
    _systemctl("reset-failed", UNIT_NAME, check=False)
    log.info("service removed", unit=str(UNIT_PATH))


def dispatch(action: str) -> None:
    """Run a service action.

    Args:
        action: "install" or "uninstall".
    """
    {"install": install, "uninstall": uninstall}[action]()
