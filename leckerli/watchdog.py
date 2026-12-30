"""Tell systemd that the server is alive, and keep an eye on the memory.

The service unit starts the program with `Type=notify` and `WatchdogSec=30`.
systemd counts the service as started only once the program has sent `READY=1`,
and it stops and starts the service again when `WATCHDOG=1` stops arriving: a
server that hangs, or that the kernel slows down too much at its memory limit,
is replaced instead of staying unusable. The messages go to the socket that
systemd names in `NOTIFY_SOCKET`.

The thread that sends them checks the memory after each ping (see
`_MemoryWatch`), so that the log tells what led to a freeze or a restart.

Outside systemd (development, the tests) the environment variables are
missing and everything here does nothing.
"""

from __future__ import annotations

import os
import socket
import threading
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)

# Set by `stop()`: the thread of the pings ends as soon as it is set.
_stopped = threading.Event()

# The folders where Linux reports the memory. The tests point these at files of their own.
_PROC = Path("/proc")
_CGROUP = Path("/sys/fs/cgroup")

_MB = 1_000_000
# A peak is logged when the memory is at least this much above the last peak
# that was logged: a few lines after a start, then only new growth.
_PEAK_STEP_MB = 10


def _address(value: str) -> bytes:
    """Give the address that the value of `NOTIFY_SOCKET` names.

    Args:
        value: The value of the variable: the path of a socket, or the name of
            an abstract socket of Linux, which starts with `@`.

    Returns:
        The address for `socket.connect`: the name of an abstract socket with
        a NUL byte in front of it, or the path of a socket in the file system.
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


def _number(path: Path, prefix: str) -> int | None:
    """Read the first number of the first line of a file that starts with `prefix`.

    Args:
        path: The file to read.
        prefix: What the line starts with; the empty string for the first line.

    Returns:
        The number, or None when the file or the line is missing or unreadable.
    """
    try:
        with path.open() as file:
            for line in file:
                if line.startswith(prefix):
                    return int(line.removeprefix(prefix).split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _cgroup() -> Path | None:
    """Give the folder of this process in the cgroup hierarchy of version 2.

    Returns:
        The folder below `_CGROUP`, or `None` when this is not Linux with
        cgroup version 2.
    """
    try:
        lines = (_PROC / "self" / "cgroup").read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        # The line of hierarchy 2 is a zero, two colons and the path, for
        # example `0::/system.slice/leckerli.service`.
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0":
            folder = _CGROUP / parts[2].lstrip("/")
            if folder.is_dir():
                return folder
    return None


def _memory(cgroup: Path) -> dict[str, int] | None:
    """Give the memory usage of the service and of the machine, in MB.

    Args:
        cgroup: The folder of the cgroup of this process (see `_cgroup`).

    Returns:
        The usage, or `None` when a file is missing or cannot be read.

        - `rss_mb` is the memory of the process.
        - `cgroup_mb` is all that is charged to the service, the page cache
          of its files included. This is what the limits of the unit apply to.
        - `anon_mb` is the part of it the kernel cannot simply drop, which is
          what matters when memory runs out.
        - `available_mb` is what the whole machine can still hand out.
        - `cgroup_peak_mb` is the highest `cgroup_mb` since the service
          started, on kernels that have it (6.8 and later).
    """
    rss = _number(_PROC / "self" / "status", "VmRSS:")
    available = _number(_PROC / "meminfo", "MemAvailable:")
    current = _number(cgroup / "memory.current", "")
    anon = _number(cgroup / "memory.stat", "anon ")
    if rss is None or available is None or current is None or anon is None:
        return None
    reading = {
        "rss_mb": rss * 1024 // _MB,
        "cgroup_mb": current // _MB,
        "anon_mb": anon // _MB,
        "available_mb": available * 1024 // _MB,
    }
    peak = _number(cgroup / "memory.peak", "")
    if peak is not None:
        reading["cgroup_peak_mb"] = peak // _MB
    return reading


def _events(cgroup: Path) -> dict[str, int]:
    """Read the counters of the kernel for the limits of the cgroup.

    Args:
        cgroup: The folder of the cgroup of this process.

    Returns:
        How often each limit was hit since the cgroup was made, by the name
        the kernel gives it (`low`, `high`, `max`, `oom`, `oom_kill`). An
        empty dict when the file is missing or unreadable.
    """
    counters: dict[str, int] = {}
    try:
        for line in (cgroup / "memory.events").read_text().splitlines():
            name, _, value = line.partition(" ")
            if value:
                counters[name] = int(value)
    except (OSError, ValueError):
        return {}
    return counters


class _MemoryWatch:
    """Checks the memory on demand and logs what is new.

    Each `check()` reads the memory (see `_memory`). A peak is logged when the
    resident or the anonymous memory is at least `_PEAK_STEP_MB` above the
    highest value logged so far: a few lines after a start, then silence
    unless the memory keeps growing. The counters of the limits of the cgroup
    are compared with the last reading, and any increase is a warning: `high`
    means the kernel takes memory from the service and slows it down, `max`
    that the limit of the unit was reached, and `oom` or `oom_kill` that the
    kernel killed a process for memory. The numbers in the line say how often
    that happened since the last line.
    """

    def __init__(self) -> None:
        # The highest values logged so far, and the counters of the last reading.
        self._rss = 0
        self._anon = 0
        self._events: dict[str, int] = {}

    def check(self) -> None:
        """Read the memory once and log what is new. Nothing is logged without Linux."""
        cgroup = _cgroup()
        if cgroup is None:
            return
        reading = _memory(cgroup)
        if reading is None:
            return
        if (
            reading["rss_mb"] >= self._rss + _PEAK_STEP_MB
            or reading["anon_mb"] >= self._anon + _PEAK_STEP_MB
        ):
            log.info("memory peak", **reading)
            # Only a line that was logged raises the mark to beat.
            self._rss = max(self._rss, reading["rss_mb"])
            self._anon = max(self._anon, reading["anon_mb"])

        events = _events(cgroup)
        hits = {
            name: count - self._events.get(name, 0)
            for name, count in events.items()
            if count > self._events.get(name, 0)
        }
        if hits:
            log.warning("memory limit reached", **hits, **reading)
        self._events = events


def _ping(interval: float) -> None:
    """Send `WATCHDOG=1` every `interval` seconds until `stop()` is called.

    The memory is checked after each ping as well.

    Args:
        interval: The seconds between two messages.
    """
    memory = _MemoryWatch()
    while True:
        try:
            memory.check()
        except Exception:  # the pings must go on whatever the reading does
            log.warning("memory not checked", exc_info=True)
        if _stopped.wait(interval):
            return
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
