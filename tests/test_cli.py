"""Tests for the command line interface."""

from __future__ import annotations

import pytest

from leckerli import cli
from leckerli.lib.camera import StdinMjpegSource


def test_serve_defaults() -> None:
    args = cli._gather_args(["serve"])

    assert args.command == "serve"
    assert args.port == 8000
    assert args.camera is False
    assert args.camera_stdin is False
    assert args.camera_idle_timeout == 15.0
    assert args.log_level == "info"
    assert args.log_format == "auto"


def test_camera_flags_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit):
        cli._gather_args(["serve", "--camera", "--camera-stdin"])


def test_service_subcommand_is_parsed() -> None:
    args = cli._gather_args(["service", "install"])

    assert args.command == "service"
    assert args.action == "install"


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli._gather_args(["--version"])

    assert exit_info.value.code == 0
    assert "leckerli" in capsys.readouterr().out


def test_env_defaults_are_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LECKERLI_PORT", "9000")
    monkeypatch.setenv("LECKERLI_CAMERA_IDLE_TIMEOUT", "0.5")
    argv = ["serve"]
    args = cli._gather_args(argv)

    cli._apply_env_defaults(args, argv)

    assert args.port == 9000
    assert args.camera_idle_timeout == 0.5


def test_explicit_flag_beats_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LECKERLI_PORT", "9000")
    argv = ["serve", "-p", "1234"]
    args = cli._gather_args(argv)

    cli._apply_env_defaults(args, argv)

    assert args.port == 1234


def test_attached_short_option_beats_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LECKERLI_PORT", "9000")
    argv = ["serve", "-p1234"]
    args = cli._gather_args(argv)

    cli._apply_env_defaults(args, argv)

    assert args.port == 1234


def test_invalid_env_value_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LECKERLI_PORT", "not-a-port")
    argv = ["serve"]
    args = cli._gather_args(argv)

    with pytest.raises(RuntimeError, match="LECKERLI_PORT"):
        cli._apply_env_defaults(args, argv)


def test_no_frame_source_without_camera_flags() -> None:
    args = cli._gather_args(["serve"])

    assert cli._build_frame_source(args) is None


def test_stdin_frame_source() -> None:
    args = cli._gather_args(["serve", "--camera-stdin"])

    assert isinstance(cli._build_frame_source(args), StdinMjpegSource)


def test_missing_picamera2_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(name: str) -> object:
        raise ImportError(name)

    monkeypatch.setattr(cli.importlib, "import_module", unavailable)
    args = cli._gather_args(["serve", "--camera"])

    with pytest.raises(RuntimeError, match="picamera2 is not available"):
        cli._build_frame_source(args)
