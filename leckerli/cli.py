"""Command line interface: the `serve` and `service` subcommands."""

import argparse
import importlib
import os
import sys
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import structlog

from . import __version__, service, watchdog
from . import logging as log_config
from .activity import Activity
from .lib import motor
from .lib.camera import Camera, FrameSource, Picamera2Source, StdinMjpegSource
from .server.api import create_server
from .settings import SettingsStore, default_config_path, default_data_dir, default_recordings_dir

log = structlog.get_logger(__name__)

_DEFAULT_WWW_DIR = Path(__file__).resolve().parent / "www"
_DEFAULT_LOG_LEVEL = "info"
_DEFAULT_LOG_FORMAT = "auto"

# The CLI is the single source of truth for these options: each one can also be
# set through the environment, but an explicit command line flag always wins.
# name -> (environment variable, converter, command line flags)
_ENV_OPTIONS: dict[str, tuple[str, Callable[[str], object], tuple[str, ...]]] = {
    "addr": ("LECKERLI_ADDR", str, ("-a", "--addr")),
    "port": ("LECKERLI_PORT", int, ("-p", "--port")),
    "config": ("LECKERLI_CONFIG", Path, ("--config",)),
    "recordings_dir": ("LECKERLI_RECORDINGS_DIR", Path, ("--recordings-dir",)),
    "data_dir": ("LECKERLI_DATA_DIR", Path, ("--data-dir",)),
    "log_level": ("LECKERLI_LOG_LEVEL", str, ("--log-level",)),
    "log_format": ("LECKERLI_LOG_FORMAT", str, ("--log-format",)),
}


def _gather_args(argv: list[str] | None = None) -> argparse.Namespace:
    root = argparse.ArgumentParser(
        prog="leckerli",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    root.add_argument("--version", action="version", version=f"leckerli {__version__}")
    subparsers = root.add_subparsers(dest="command", required=True)
    parser = subparsers.add_parser(
        "serve",
        help="API and camera server",
        description="This command starts the leckerli server ",
        epilog="For details refer to https://github.com/lsg551/leckerli",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument(
        "-a", "--addr", default="0.0.0.0", help="host address the server should bind to"
    )
    parser.add_argument(
        "-p", "--port", type=int, default=80, help="port the server is listening on"
    )
    camera_group = parser.add_mutually_exclusive_group()
    camera_group.add_argument(
        "-c",
        "--camera",
        action="store_true",
        help="stream from the native camera (on demand)",
    )
    camera_group.add_argument(
        "--camera-stdin",
        action="store_true",
        help="read an MJPEG stream from stdin (debugging)",
    )
    mocks = parser.add_argument_group("mock", "mock components for development")
    mocks.add_argument(
        "--mock-servo",
        action="store_true",
        help="dispense with a servo that is not there: it turns in the log only",
    )
    mocks.add_argument(
        "--mock-log",
        action="store_true",
        help="the log of the service is a sample, so that the System page has something"
        " to download",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=default_config_path(),
        metavar="PATH",
        help="config file; the settings in it are edited on the web page",
    )
    parser.add_argument(
        "--recordings-dir",
        type=Path,
        default=default_recordings_dir(),
        metavar="PATH",
        help="folder for the recordings of dispenses",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=default_data_dir(),
        metavar="PATH",
        help="folder for what the device writes while it runs, such as the activity log",
    )
    parser.add_argument(
        "--log-level",
        choices=["critical", "error", "warning", "info", "debug"],
        default=_DEFAULT_LOG_LEVEL,
        help="logging verbosity",
    )
    parser.add_argument(
        "--log-format",
        choices=["auto", "json", "text"],
        default=_DEFAULT_LOG_FORMAT,
        help="log format; 'auto' uses text on a TTY and JSON otherwise",
    )
    service = subparsers.add_parser("service", help="manage the leckerli systemd service")
    actions = service.add_subparsers(dest="action", required=True, metavar="ACTION")
    actions.add_parser("install", help="set the service up and start it")
    actions.add_parser(
        "uninstall", help="remove the service; the config file and the recordings stay"
    )

    return root.parse_args(argv)


def _flag_passed(argv: list[str] | None, flags: tuple[str, ...]) -> bool:
    """Check the command line for flags that were passed explicitly.

    Args:
        argv: The arguments to search; `sys.argv` is used if it is None.
        flags: The flags to look for, e.g. ("-p", "--port").

    Returns:
        True if any of the flags was passed, including forms such as
        "--port=8000" or "-p8000".
    """
    arguments = sys.argv[1:] if argv is None else argv

    for argument in arguments:
        for flag in flags:
            if argument == flag or argument.startswith(f"{flag}="):
                return True
            # attached short option, e.g. "-p8000"
            if len(flag) == 2 and argument.startswith(flag) and len(argument) > 2:
                return True

    return False


def _apply_env_defaults(args: argparse.Namespace, argv: list[str] | None) -> None:
    """Apply LECKERLI_* environment variables to options not passed explicitly.

    Args:
        args: The parsed options; updated in place.
        argv: The command line the options were parsed from, or None for
            `sys.argv`.

    Raises:
        RuntimeError: If an environment variable holds an invalid value.
    """
    for name, (env_key, convert, flags) in _ENV_OPTIONS.items():
        if _flag_passed(argv, flags):
            continue

        raw = os.environ.get(env_key)
        if raw is None:
            continue

        try:
            setattr(args, name, convert(raw))
        except ValueError as error:
            raise RuntimeError(f"invalid {env_key}={raw!r}") from error


def _build_frame_source(args: argparse.Namespace) -> FrameSource | None:
    """Give the frame source that the options ask for, or None without a camera.

    Raises:
        RuntimeError: If the camera of the Pi was asked for and picamera2 is
            not installed.
    """
    if not (args.camera or args.camera_stdin):
        return None

    if args.camera_stdin:
        source = StdinMjpegSource()
        if not source.can_record:
            # The page then says that no camera is connected; here it says why.
            log.warning("ffmpeg is not installed, so the camera on stdin cannot be recorded")
        return source

    try:
        picamera2: Any = importlib.import_module("picamera2")
    except ImportError as error:
        raise RuntimeError(
            "picamera2 is not available. Install it with "
            "'apt install python3-picamera2', or pass '--camera-stdin' to read "
            "an MJPEG stream from stdin, e.g. "
            '"rpicam-vid -t 0 --codec mjpeg --inline -o - | leckerli serve --camera-stdin"'
        ) from error

    # The hardware encoder of the camera writes the recordings; picamera2's
    # `PyavOutput` puts them into mp4 files. Both are made only when a
    # recording starts. A recording is written to a name ending in `.mp4.part`
    # (see `Recorder`), which does not say its format: PyAV would not know what
    # to write and fail. So the format is named.
    encoders: Any = importlib.import_module("picamera2.encoders")
    outputs: Any = importlib.import_module("picamera2.outputs")
    source = Picamera2Source(
        cast(Callable[[], Camera], picamera2.Picamera2),
        encoder_factory=lambda bitrate, fps: encoders.H264Encoder(bitrate=bitrate, framerate=fps),
        output_factory=lambda path: outputs.PyavOutput(str(path), format="mp4"),
    )
    # A camera that cannot be opened must not stop the server: the web page
    # and dispensing still work, and every `/video` request tries the camera
    # again.
    try:
        source.probe()
    except Exception as error:  # noqa: BLE001 - reported, not handled
        log.warning("camera unavailable at startup", error=str(error))
    return source


def _cmd_serve(args: argparse.Namespace, keep_level: str | None = None) -> None:
    if args.mock_servo:
        # The tests replace the servo the same way.
        motor.Servo = motor.MockServo
    log.info(
        "starting leckerli",
        version=__version__,
        addr=args.addr,
        port=args.port,
        camera=args.camera,
        camera_stdin=args.camera_stdin,
        mock_servo=args.mock_servo,
    )

    frame_source = _build_frame_source(args)

    # systemd sets INVOCATION_ID for a service. Only then does the log go to
    # the journal; started by hand, it goes to the terminal, and the sample
    # stands in when it is asked for.
    journal: service.Journal | None = None
    if "INVOCATION_ID" in os.environ:
        journal = service.Journal()
    elif args.mock_log:
        journal = service.MockJournal()

    server = create_server(
        args.addr,
        args.port,
        cls=ThreadingHTTPServer,
        www_dir=_DEFAULT_WWW_DIR,
        frame_source=frame_source,
        settings=SettingsStore(args.config),
        recordings_dir=args.recordings_dir,
        activity=Activity(args.data_dir / "activity.jsonl"),
        journal=journal,
    )
    # The server applied the level that is stored. One that was given for
    # this run is kept at the start; what the owner saves on the System page
    # applies from then on.
    if keep_level is not None:
        log_config.set_level(keep_level)

    # systemd counts the service as started only now, and it starts the
    # service again when the pings of the thread stop.
    watchdog.ready()
    watchdog.start()

    try:
        server.serve_forever()
    finally:
        server.server_close()


def run(argv: list[str] | None = None) -> None:
    """Run the CLI: parse the arguments and dispatch to the subcommand.

    Args:
        argv: The command line arguments; `sys.argv` is used if it is None.

    Raises:
        RuntimeError: If an environment variable holds an invalid value, or
            picamera2 is not installed.
    """
    args = _gather_args(argv)

    if args.command == "serve":
        _apply_env_defaults(args, argv)
        log_config.configure(
            level=args.log_level,
            fmt=cast(log_config.LogFormat, args.log_format),
        )
        given = _flag_passed(argv, ("--log-level",)) or "LECKERLI_LOG_LEVEL" in os.environ
        _cmd_serve(args, keep_level=args.log_level if given else None)
    else:
        service.dispatch(args.action)
