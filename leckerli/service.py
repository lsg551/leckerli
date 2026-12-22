"""Install, remove and inspect the leckerli systemd unit.

The unit template ships inside the package (``leckerli/data/leckerli.service``)
with an ``{exec_start}`` placeholder. It is rendered from the interpreter that
is currently running, so the installed unit always points at the venv that
contains leckerli -- no hardcoded paths.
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
SERVICE_ARGS = ("serve", "--camera")


def _leckerli_executable() -> str:
    """Return the path to the leckerli console script for this interpreter."""
    sibling = Path(sys.executable).parent / "leckerli"
    if sibling.exists():
        return str(sibling)

    found = shutil.which("leckerli")
    if found is not None:
        return found

    raise RuntimeError("could not locate the leckerli executable")


def _render_unit() -> str:
    template = files("leckerli").joinpath("data/leckerli.service").read_text()
    exec_start = " ".join((_leckerli_executable(), *SERVICE_ARGS))
    return template.replace("{exec_start}", exec_start)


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
    """Render and enable the unit. Must run as root."""
    _require_root("installing the service")
    UNIT_PATH.write_text(_render_unit())
    _systemctl("daemon-reload")
    _systemctl("enable", "--now", UNIT_NAME)
    log.info("service installed", unit=str(UNIT_PATH))


def uninstall() -> None:
    """Disable and delete the unit. Idempotent; must run as root."""
    _require_root("removing the service")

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


def status() -> None:
    """Log whether the unit is active and exit non-zero when it is not."""
    result = _systemctl("is-active", UNIT_NAME, check=False)
    state = result.stdout.strip() or "unknown"
    log.info("service status", unit=UNIT_NAME, state=state)

    if state != "active":
        raise SystemExit(1)


def dispatch(action: str) -> None:
    {"install": install, "uninstall": uninstall, "status": status}[action]()
