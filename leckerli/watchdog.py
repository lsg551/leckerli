"""Tell systemd that the server is alive.

The service unit starts the program with `Type=notify` and `WatchdogSec=30`.
systemd counts the service as started only once the program has sent `READY=1`,
and it stops and starts the service again when `WATCHDOG=1` stops arriving: a
server that hangs, or that the kernel slows down too much at its memory limit,
is replaced instead of staying unusable. The messages go to the socket that
systemd names in `NOTIFY_SOCKET`.

Outside systemd (development, the tests) the environment variables are
missing and everything here does nothing.
"""

from __future__ import annotations

import os
import socket
import threading

import structlog

log = structlog.get_logger(__name__)

# Set by `stop()`: the thread of the pings ends as soon as it is set.
_stopped = threading.Event()


def _address(value: str) -> bytes:
    """Give the address that the value of `NOTIFY_SOCKET` names.

    Args:
        value: The value of the variable: the path of a socket, or the name of
            an abstract socket of Linux, which starts with `@`.

    Returns:
        The address for `socket.connect`. An abstract socket is its name with
        a NUL byte in front, where a path has its first character.
    """
    address = os.fsencode(value)
    return b"\0" + address[1:] if address.startswith(b"@") else address


def _notify(message: bytes) -> None:
    """Send one message to systemd.

    Args:
        message: The message, for example `b"READY=1"`.

    Raises:
        OSError: When the socket of systemd cannot be reached. Nothing is sent
            when there is none, which is the case outside systemd.
    """
    socket_path = os.environ.get("NOTIFY_SOCKET")
    if socket_path is None:
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.connect(_address(socket_path))
        sock.send(message)


def ready() -> None:
    """Tell systemd that the service has started, so that it counts as started.

    Does nothing outside systemd. A message that cannot be sent is logged, not
    raised: systemd then starts the service again after its start timeout.
    """
    try:
        _notify(b"READY=1")
    except OSError as error:
        log.warning("could not tell systemd that the service started", error=str(error))


def _ping(interval: float) -> None:
    """Send `WATCHDOG=1` every `interval` seconds until `stop()` is called.

    Args:
        interval: The seconds between two messages.
    """
    while not _stopped.wait(interval):
        try:
            _notify(b"WATCHDOG=1")
        except OSError as error:
            # systemd closes its socket when it stops the service.
            log.debug("watchdog ping not sent", error=str(error))


def start() -> threading.Thread | None:
    """Start telling systemd that the service is alive, in a daemon thread.

    Returns:
        The thread, which sends `WATCHDOG=1` every half of the time that
        `WATCHDOG_USEC` names. `None` when systemd asks for no pings, which is
        the case outside a service with `WatchdogSec=`.
    """
    try:
        interval = int(os.environ["WATCHDOG_USEC"]) / 2_000_000
    except (KeyError, ValueError):
        return None
    if interval <= 0:
        return None
    _stopped.clear()
    thread = threading.Thread(target=_ping, args=(interval,), name="leckerli-watchdog", daemon=True)
    thread.start()
    return thread


def stop() -> None:
    """End the thread of `start()`."""
    _stopped.set()
