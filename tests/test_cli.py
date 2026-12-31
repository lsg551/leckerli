from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
import structlog

from leckerli import cli
from leckerli.activity import DISPENSE, Activity
from leckerli.lib import camera, motor
from leckerli.lib.camera import Picamera2Source, StdinMjpegSource
from leckerli.service import Journal, MockJournal
from leckerli.settings import Settings, SettingsStore


def test_serve_defaults() -> None:
    args = cli._gather_args(["serve"])

    assert args.command == "serve"
    assert args.port == 80
    assert args.camera is False
    assert args.camera_stdin is False
    assert args.mock_servo is False
    assert args.mock_log is False
    assert args.config == cli.default_config_path()
    assert args.recordings_dir == cli.default_recordings_dir()
    assert args.data_dir == cli.default_data_dir()
    assert args.data_dir / "recordings" == args.recordings_dir
    assert args.log_level == "info"
    assert args.log_format == "auto"


def test_camera_flags_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit):
        cli._gather_args(["serve", "--camera", "--camera-stdin"])


@pytest.mark.parametrize("action", ["install", "uninstall"])
def test_service_actions_are_subcommands(action: str) -> None:
    args = cli._gather_args(["service", action])

    assert args.command == "service"
    assert args.action == action


def test_service_without_an_action_is_refused() -> None:
    with pytest.raises(SystemExit):
        cli._gather_args(["service"])


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli._gather_args(["--version"])

    assert exit_info.value.code == 0
    assert "leckerli" in capsys.readouterr().out


def test_env_defaults_are_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LECKERLI_PORT", "9000")
    monkeypatch.setenv("LECKERLI_CONFIG", "/tmp/leckerli.json")
    monkeypatch.setenv("LECKERLI_RECORDINGS_DIR", "/tmp/recordings")
    monkeypatch.setenv("LECKERLI_DATA_DIR", "/tmp/data")
    argv = ["serve"]
    args = cli._gather_args(argv)

    cli._apply_env_defaults(args, argv)

    assert args.port == 9000
    assert args.config == Path("/tmp/leckerli.json")
    assert args.recordings_dir == Path("/tmp/recordings")
    assert args.data_dir == Path("/tmp/data")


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


def test_a_camera_on_stdin_without_ffmpeg_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(camera.shutil, "which", lambda name: None)

    with structlog.testing.capture_logs() as logs:
        source = cli._build_frame_source(cli._gather_args(["serve", "--camera-stdin"]))

    assert isinstance(source, StdinMjpegSource)
    assert not source.can_record
    assert [entry["event"] for entry in logs] == [
        "ffmpeg is not installed, so the camera on stdin cannot be recorded"
    ]


def test_missing_picamera2_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(name: str) -> object:
        raise ImportError(name)

    monkeypatch.setattr(cli.importlib, "import_module", unavailable)
    args = cli._gather_args(["serve", "--camera"])

    with pytest.raises(RuntimeError, match="picamera2 is not available"):
        cli._build_frame_source(args)


def test_camera_that_cannot_open_is_logged_not_fatal(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenCamera:
        def __init__(self) -> None:
            raise RuntimeError("camera unavailable")

    fake_picamera2 = SimpleNamespace(Picamera2=BrokenCamera)
    monkeypatch.setattr(cli.importlib, "import_module", lambda name: fake_picamera2)
    args = cli._gather_args(["serve", "--camera"])

    with structlog.testing.capture_logs() as logs:
        source = cli._build_frame_source(args)

    assert isinstance(source, Picamera2Source)
    assert [entry["event"] for entry in logs] == ["camera unavailable at startup"]


def test_a_recording_names_the_format_of_its_file(monkeypatch: pytest.MonkeyPatch) -> None:
    # PyAV cannot tell the format of a name ending in ".mp4.part", which is
    # what a recording is written to, and fails. The server names the format.
    encoders: list[object] = []
    outputs: list[tuple[str, dict[str, object]]] = []

    def camera() -> None:
        raise RuntimeError("camera unavailable")

    modules = {
        "picamera2": SimpleNamespace(Picamera2=camera),
        "picamera2.encoders": SimpleNamespace(
            H264Encoder=lambda **options: encoders.append(options)
        ),
        "picamera2.outputs": SimpleNamespace(
            PyavOutput=lambda name, **options: outputs.append((name, options))
        ),
    }
    monkeypatch.setattr(cli.importlib, "import_module", modules.__getitem__)
    with structlog.testing.capture_logs():
        source = cli._build_frame_source(cli._gather_args(["serve", "--camera"]))

    assert isinstance(source, Picamera2Source)
    name = "leckerli-0.1.0-20260101-000000-000000.mp4.part"
    assert source._output_factory(Path(name)) is None
    source._encoder_factory(4_000_000, 30)
    assert outputs == [(name, {"format": "mp4"})]
    assert encoders == [{"bitrate": 4_000_000, "framerate": 30}]


def test_serve_passes_the_options_to_the_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    created: dict[str, object] = {}

    class FakeServer:
        def serve_forever(self) -> None:
            created["served"] = True

        def server_close(self) -> None:
            created["closed"] = True

    def fake_create_server(host: str, port: int, **kwargs: object) -> FakeServer:
        created.update(host=host, port=port, **kwargs)
        return FakeServer()

    monkeypatch.setattr(cli, "create_server", fake_create_server)

    # A runner or a shell may be a service of systemd itself, so that its
    # variable names one; this server is started by hand.
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    config_file = tmp_path / "config.json"
    recordings = tmp_path / "recordings"
    data = tmp_path / "data"
    cli.run(
        [
            "serve",
            "-a",
            "127.0.0.1",
            "-p",
            "9000",
            "--config",
            str(config_file),
            "--recordings-dir",
            str(recordings),
            "--data-dir",
            str(data),
        ]
    )

    # The store reads the file the flag names; a missing file means the defaults.
    settings = created.pop("settings")
    assert isinstance(settings, SettingsStore)
    assert settings.path == config_file
    # The activity log is kept in the data folder.
    activity = created.pop("activity")
    assert isinstance(activity, Activity)
    assert activity.path == data / "activity.jsonl"
    assert activity.counts(DISPENSE) == {}
    assert settings.current == Settings()
    assert created == {
        "host": "127.0.0.1",
        "port": 9000,
        "cls": cli.ThreadingHTTPServer,
        "www_dir": cli._DEFAULT_WWW_DIR,
        "frame_source": None,
        "recordings_dir": recordings,
        # Started by hand, the log goes to the terminal, not to the journal.
        "journal": None,
        "served": True,
        "closed": True,
    }


@pytest.mark.parametrize(
    ("as_a_service", "with_the_sample", "journal"),
    [(False, False, None), (False, True, MockJournal), (True, True, Journal)],
    ids=["by hand", "by hand, with the sample", "as a service"],
)
def test_serve_hands_the_server_its_journal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    as_a_service: bool,
    with_the_sample: bool,
    journal: type[Journal] | None,
) -> None:
    journals: list[Journal | None] = []

    class FakeServer:
        def serve_forever(self) -> None:
            pass

        def server_close(self) -> None:
            pass

    def fake_create_server(*args: object, journal: Journal | None, **kwargs: object) -> FakeServer:
        journals.append(journal)
        return FakeServer()

    monkeypatch.setattr(cli, "create_server", fake_create_server)
    argv = ["serve", "--config", str(tmp_path / "config.json")]
    if with_the_sample:
        argv.append("--mock-log")

    # systemd sets the variable for a service, and only then goes the log to
    # its journal. A runner or a shell may be a service itself, so a start by
    # hand takes the variable away.
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    if as_a_service:
        monkeypatch.setenv("INVOCATION_ID", "6a4d0a1e-c6e0-4d0b-9f6a-2d3b4c5d6e7f")
    cli.run(argv)

    # By hand there is no log to download, unless the sample is asked for. As
    # a service the journal holds the real log, whatever the flag says.
    (handed_over,) = journals
    if journal is None:
        assert handed_over is None
    else:
        assert type(handed_over) is journal
        assert handed_over.unit == cli.service.UNIT_NAME


@pytest.mark.parametrize(
    ("arguments", "variable"),
    [(["--log-level", "debug"], None), ([], "debug")],
    ids=["flag", "variable"],
)
def test_a_level_given_for_a_run_is_kept_at_the_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    arguments: list[str],
    variable: str | None,
) -> None:
    # The stored level is another one: a level given for a run wins at the
    # start, and what the owner saves on the System page applies from then on.
    config = tmp_path / "config.json"
    config.write_text('{"log_level": "warning"}')

    class FakeServer:
        def serve_forever(self) -> None:
            pass

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(cli, "create_server", lambda *args, **kwargs: FakeServer())
    monkeypatch.delenv("LECKERLI_LOG_LEVEL", raising=False)
    if variable is not None:
        monkeypatch.setenv("LECKERLI_LOG_LEVEL", variable)

    cli.run(["serve", "--config", str(config), *arguments])

    assert logging.getLogger().getEffectiveLevel() == logging.DEBUG


def test_serve_tells_systemd_that_it_is_ready(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    order: list[str] = []

    class FakeServer:
        def serve_forever(self) -> None:
            order.append("serving")

        def server_close(self) -> None:
            pass

    def fake_create_server(*args: object, **kwargs: object) -> FakeServer:
        order.append("server created")
        return FakeServer()

    monkeypatch.setattr(cli, "create_server", fake_create_server)
    monkeypatch.setattr(cli.watchdog, "ready", lambda: order.append("ready"))
    monkeypatch.setattr(cli.watchdog, "start", lambda: order.append("pings started"))

    cli.run(["serve", "--config", str(tmp_path / "config.json")])

    # systemd counts the service as started only once the port is taken.
    assert order == ["server created", "ready", "pings started", "serving"]


def test_the_mock_servo_replaces_the_servo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class FakeServer:
        def serve_forever(self) -> None:
            pass

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(cli, "create_server", lambda *args, **kwargs: FakeServer())
    # Whatever the flag does, the servo is the real one again after the test.
    monkeypatch.setattr(motor, "Servo", object)
    argv = ["serve", "--config", str(tmp_path / "config.json")]

    cli.run(argv)
    assert motor.Servo is object

    cli.run([*argv, "--mock-servo"])
    assert motor.Servo is motor.MockServo
