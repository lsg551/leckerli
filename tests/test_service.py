from __future__ import annotations

import os
from pathlib import Path

import pytest
import structlog

from leckerli import service


class Result:
    """Stands in for `subprocess.CompletedProcess`."""

    def __init__(
        self,
        stdout: str = "",
        returncode: int = 0,
        stderr: str = "",
    ) -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


@pytest.fixture(autouse=True)
def journal_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of the journal, in the folder of the test: no test makes the real one."""
    path = tmp_path / "journal"
    monkeypatch.setattr(service, "JOURNAL_DIR", path)
    return path


@pytest.fixture(autouse=True)
def commands(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Note the commands of `_keep_journal` instead of running them.

    They are the commands that the installer runs next to `systemctl`.
    """
    calls: list[tuple[str, ...]] = []

    def fake_run(command: tuple[str, ...], **kwargs: object) -> Result:
        calls.append(tuple(command))
        return Result()

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    return calls


@pytest.fixture
def unit_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "leckerli.service"
    monkeypatch.setattr(service, "UNIT_PATH", path)
    monkeypatch.setattr(service, "_require_root", lambda action: None)
    return path


@pytest.fixture
def motd_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "01-leckerli"
    monkeypatch.setattr(service, "MOTD_PATH", path)
    return path


@pytest.fixture
def link_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "leckerli"
    monkeypatch.setattr(service, "LINK_PATH", path)
    return path


@pytest.fixture
def systemctl_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    def fake_systemctl(*args: str, check: bool = True) -> Result:
        calls.append(args)
        return Result(stdout="active")

    monkeypatch.setattr(service, "_systemctl", fake_systemctl)
    return calls


def test_render_unit_points_at_this_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_leckerli_executable", lambda: "/opt/leckerli/bin/leckerli")

    unit = service._render_unit()

    # The recordings of the service do not go to the data folder of root.
    assert (
        "ExecStart=/opt/leckerli/bin/leckerli serve --camera --config /etc/leckerli/config.json"
        " --data-dir /var/lib/leckerli --recordings-dir /var/lib/leckerli/recordings" in unit
    )
    # No placeholder is left.
    assert "{" not in unit


def test_render_motd_reads_the_version_from_this_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_leckerli_executable", lambda: "/opt/leckerli/bin/leckerli")

    motd = service._render_motd()

    assert "/opt/leckerli/bin/leckerli --version" in motd
    assert "{leckerli}" not in motd


def test_leckerli_executable_falls_back_to_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.sys, "executable", "/nonexistent/python")
    monkeypatch.setattr(service.shutil, "which", lambda name: "/usr/bin/leckerli")

    assert service._leckerli_executable() == "/usr/bin/leckerli"


def test_leckerli_executable_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.sys, "executable", "/nonexistent/python")
    monkeypatch.setattr(service.shutil, "which", lambda name: None)

    with pytest.raises(RuntimeError, match="could not locate"):
        service._leckerli_executable()


def test_systemctl_reports_stderr_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        service.subprocess,
        "run",
        lambda *args, **kwargs: Result(returncode=1, stderr="unit not found"),
    )

    with pytest.raises(RuntimeError, match="unit not found"):
        service._systemctl("daemon-reload")


def test_install_writes_the_unit_and_banner_and_starts_the_service(
    unit_path: Path,
    motd_path: Path,
    link_path: Path,
    systemctl_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_leckerli_executable", lambda: "/usr/bin/leckerli")

    service.install()

    assert "ExecStart=/usr/bin/leckerli serve --camera" in unit_path.read_text()
    assert "/usr/bin/leckerli --version" in motd_path.read_text()
    assert motd_path.stat().st_mode & 0o777 == 0o755
    assert os.readlink(link_path) == "/usr/bin/leckerli"
    assert systemctl_calls == [
        ("show", "--property=RuntimeWatchdogUSec"),
        ("daemon-reload",),
        ("enable", service.UNIT_NAME),
        ("restart", service.UNIT_NAME),
    ]


def test_install_enables_the_service_even_if_the_banner_fails(
    unit_path: Path,
    tmp_path: Path,
    systemctl_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A system without /etc/update-motd.d: the folder does not exist.
    monkeypatch.setattr(service, "MOTD_PATH", tmp_path / "missing" / "01-leckerli")
    monkeypatch.setattr(service, "_leckerli_executable", lambda: "/usr/bin/leckerli")

    with pytest.raises(FileNotFoundError):
        service.install()

    assert unit_path.exists()
    assert systemctl_calls == [
        ("show", "--property=RuntimeWatchdogUSec"),
        ("daemon-reload",),
        ("enable", service.UNIT_NAME),
        ("restart", service.UNIT_NAME),
    ]


@pytest.mark.parametrize(
    ("answer", "warns"),
    [
        ("RuntimeWatchdogUSec=1min\n", False),
        ("RuntimeWatchdogUSec=infinity\n", True),
        ("RuntimeWatchdogUSec=0\n", True),
        # What `systemctl` answers when it cannot: nothing.
        ("", False),
    ],
)
def test_install_warns_when_the_hardware_watchdog_is_off(
    unit_path: Path,
    motd_path: Path,
    link_path: Path,
    answer: str,
    warns: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_systemctl(*args: str, check: bool = True) -> Result:
        return Result(stdout=answer if args[0] == "show" else "active")

    monkeypatch.setattr(service, "_systemctl", fake_systemctl)
    monkeypatch.setattr(service, "_leckerli_executable", lambda: "/usr/bin/leckerli")

    with structlog.testing.capture_logs() as logs:
        service.install()

    assert unit_path.exists()
    warnings = [entry["event"] for entry in logs if entry["log_level"] == "warning"]
    assert warnings == (["the hardware watchdog of the system is off"] if warns else [])


def test_install_keeps_the_journal_on_the_card(
    unit_path: Path,
    motd_path: Path,
    link_path: Path,
    journal_dir: Path,
    commands: list[tuple[str, ...]],
    systemctl_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_leckerli_executable", lambda: "/usr/bin/leckerli")

    service.install()

    # journald is asked to flush the journal into the new folder, and the
    # rules of systemd for the folder are applied to it.
    assert journal_dir.is_dir()
    assert commands == [
        ("journalctl", "--flush"),
        ("systemd-tmpfiles", "--create", f"--prefix={journal_dir}"),
    ]

    # An installation that finds the folder changes nothing more of it.
    commands.clear()
    service.install()

    assert commands == []


def test_install_replaces_an_old_link(link_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    link_path.symlink_to("/old/leckerli")
    monkeypatch.setattr(service, "_leckerli_executable", lambda: "/usr/bin/leckerli")

    service._link_on_path()

    assert os.readlink(link_path) == "/usr/bin/leckerli"


def test_install_finishes_when_a_file_is_in_the_way_on_the_path(
    unit_path: Path,
    motd_path: Path,
    link_path: Path,
    systemctl_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The first installer left its old binary at that path.
    link_path.write_text("the old leckerli binary")
    monkeypatch.setattr(service, "_leckerli_executable", lambda: "/usr/bin/leckerli")

    with structlog.testing.capture_logs() as logs:
        service.install()

    assert unit_path.exists()
    assert link_path.read_text() == "the old leckerli binary"
    assert [(entry["event"], entry["log_level"]) for entry in logs] == [
        ("leckerli is not on the PATH", "warning")
    ]
    assert str(link_path) in logs[0]["reason"]


def test_uninstall_removes_the_link_but_not_a_file(unit_path: Path, link_path: Path) -> None:
    link_path.symlink_to("/opt/leckerli/bin/leckerli")

    service.uninstall()

    assert not link_path.is_symlink()

    link_path.write_text("the user's own script")
    service.uninstall()

    assert link_path.read_text() == "the user's own script"


def test_uninstall_is_idempotent(
    unit_path: Path,
    motd_path: Path,
    systemctl_calls: list[tuple[str, ...]],
) -> None:
    motd_path.write_text("leftover banner")

    service.uninstall()

    assert systemctl_calls == []
    assert not unit_path.exists()
    assert not motd_path.exists()


def test_uninstall_removes_the_unit_and_the_banner(
    unit_path: Path,
    motd_path: Path,
    systemctl_calls: list[tuple[str, ...]],
) -> None:
    unit_path.write_text("dummy")
    motd_path.write_text("dummy")

    service.uninstall()

    assert not unit_path.exists()
    assert not motd_path.exists()
    assert ("disable", "--now", service.UNIT_NAME) in systemctl_calls
    assert ("daemon-reload",) in systemctl_calls


def test_require_root_rejects_non_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.os, "geteuid", lambda: 1000)

    with pytest.raises(RuntimeError, match="requires root"):
        service.install()


def test_dispatch_rejects_unknown_actions() -> None:
    with pytest.raises(KeyError):
        service.dispatch("explode")
