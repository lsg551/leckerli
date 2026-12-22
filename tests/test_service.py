"""Tests for the systemd service management."""

from __future__ import annotations

from pathlib import Path

import pytest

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


@pytest.fixture
def unit_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "leckerli.service"
    monkeypatch.setattr(service, "UNIT_PATH", path)
    monkeypatch.setattr(service, "_require_root", lambda action: None)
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

    assert "ExecStart=/opt/leckerli/bin/leckerli serve --camera" in unit
    assert "{exec_start}" not in unit
    assert "MemoryMax=448M" in unit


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


def test_install_writes_and_enables_the_unit(
    unit_path: Path,
    systemctl_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_leckerli_executable", lambda: "/usr/bin/leckerli")

    service.install()

    assert "ExecStart=/usr/bin/leckerli serve --camera" in unit_path.read_text()
    assert ("daemon-reload",) in systemctl_calls
    assert ("enable", "--now", service.UNIT_NAME) in systemctl_calls


def test_uninstall_is_idempotent(
    unit_path: Path,
    systemctl_calls: list[tuple[str, ...]],
) -> None:
    service.uninstall()

    assert systemctl_calls == []
    assert not unit_path.exists()


def test_uninstall_removes_the_unit(
    unit_path: Path,
    systemctl_calls: list[tuple[str, ...]],
) -> None:
    unit_path.write_text("dummy")

    service.uninstall()

    assert not unit_path.exists()
    assert ("disable", "--now", service.UNIT_NAME) in systemctl_calls
    assert ("daemon-reload",) in systemctl_calls


def test_status_succeeds_when_active(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_systemctl", lambda *args, check=True: Result(stdout="active"))

    service.status()


def test_status_exits_non_zero_when_inactive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        service, "_systemctl", lambda *args, check=True: Result(stdout="inactive", returncode=3)
    )

    with pytest.raises(SystemExit) as exit_info:
        service.status()

    assert exit_info.value.code == 1


def test_require_root_rejects_non_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.os, "geteuid", lambda: 1000)

    with pytest.raises(RuntimeError, match="requires root"):
        service.install()


def test_dispatch_rejects_unknown_actions() -> None:
    with pytest.raises(KeyError):
        service.dispatch("explode")
