from __future__ import annotations

import shutil
import socket
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog

from leckerli import watchdog
from tests.helpers import wait_until


@pytest.fixture
def linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Stands in for the files from which Linux reports the memory.

    The files of /proc and of the cgroup of the service hold numbers that a
    test may rewrite between two readings.

    Returns:
        The folder that stands in for /proc, and the one for the cgroup.
    """
    proc = tmp_path / "proc"
    cgroup = tmp_path / "cgroup" / "system.slice" / "leckerli.service"
    (proc / "self").mkdir(parents=True)
    cgroup.mkdir(parents=True)
    # The line of hierarchy 2 is a zero, two colons and the path.
    # The line of hierarchy 2: its number, an empty list of controllers and
    # the path of the service.
    (proc / "self" / "cgroup").write_text(
        ":".join(("0", "", "/system.slice/leckerli.service")) + chr(10)
    )
    (proc / "self" / "status").write_text("Name:\tleckerli\nVmRSS: 50000 kB\nVmSwap: 0 kB\n")
    (proc / "meminfo").write_text("MemTotal: 440000 kB\nMemAvailable: 250000 kB\n")
    (cgroup / "memory.current").write_text("123456789\n")
    # `anon_thp` starts like `anon`: the line is found by its whole name.
    (cgroup / "memory.stat").write_text("anon 50000000\nfile 73000000\nanon_thp 0\n")
    (cgroup / "memory.events").write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n")
    (cgroup / "memory.peak").write_text("200000000\n")
    monkeypatch.setattr(watchdog, "_PROC", proc)
    monkeypatch.setattr(watchdog, "_CGROUP", tmp_path / "cgroup")
    return proc, cgroup


@pytest.fixture
def systemd(monkeypatch: pytest.MonkeyPatch) -> Iterator[socket.socket]:
    """A socket that stands in for the one of systemd, named in NOTIFY_SOCKET.

    It lives in a folder of its own, because macOS limits the path of a
    socket to 104 bytes and the folder of `tmp_path` is longer than that.
    """
    folder = tempfile.TemporaryDirectory()
    path = f"{folder.name}/notify"
    try:
        receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        receiver.bind(path)
        receiver.settimeout(5)
        monkeypatch.setenv("NOTIFY_SOCKET", path)
        monkeypatch.delenv("WATCHDOG_USEC", raising=False)
        yield receiver
    finally:
        receiver.close()
        folder.cleanup()


@pytest.mark.parametrize(
    ("value", "address"),
    [
        ("/run/systemd/notify", b"/run/systemd/notify"),
        # systemd names an abstract socket of Linux, which is its name behind
        # a NUL byte.
        ("@/org/freedesktop/systemd1/notify", b"\0/org/freedesktop/systemd1/notify"),
    ],
)
def test_the_address_of_the_socket_of_systemd(value: str, address: bytes) -> None:
    assert watchdog._address(value) == address


def test_systemd_hears_that_the_service_has_started_and_is_alive(
    systemd: socket.socket, monkeypatch: pytest.MonkeyPatch
) -> None:
    # systemd asks for a ping every 0.2 s, so one arrives every 0.1 s.
    monkeypatch.setenv("WATCHDOG_USEC", "200000")
    watchdog.ready()

    thread = watchdog.start()
    assert thread is not None
    try:
        assert systemd.recv(64) == b"READY=1"
        assert systemd.recv(64) == b"WATCHDOG=1"
        assert systemd.recv(64) == b"WATCHDOG=1"
    finally:
        watchdog.stop()
        thread.join(timeout=5)

    assert not thread.is_alive()


def test_outside_systemd_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)

    watchdog.ready()

    assert watchdog.start() is None


@pytest.mark.parametrize("usec", ["0", "", "soon"])
def test_no_thread_when_systemd_asks_for_no_pings(
    monkeypatch: pytest.MonkeyPatch, usec: str
) -> None:
    monkeypatch.setenv("NOTIFY_SOCKET", "/nonexistent")
    monkeypatch.setenv("WATCHDOG_USEC", usec)

    assert watchdog.start() is None


def test_what_cannot_be_sent_is_logged_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "no-such-socket"))
    monkeypatch.setenv("WATCHDOG_USEC", "200000")

    with structlog.testing.capture_logs() as logs:
        watchdog.ready()
        thread = watchdog.start()
        assert thread is not None
        try:
            # Lines of other tests can arrive as well, so wait for this one.
            assert wait_until(lambda: any(e["event"] == "watchdog ping not sent" for e in logs))
        finally:
            watchdog.stop()
            thread.join(timeout=5)

    levels = {entry["event"]: entry["log_level"] for entry in logs}
    assert levels["could not tell systemd that the service started"] == "warning"
    assert levels["watchdog ping not sent"] == "debug"


def test_the_memory_of_linux_is_logged_in_mb(linux: tuple[Path, Path]) -> None:
    with structlog.testing.capture_logs() as logs:
        watchdog._MemoryWatch().check()

    (peak,) = [entry for entry in logs if entry["event"] == "memory peak"]
    assert {
        key: peak[key]
        for key in ("rss_mb", "cgroup_mb", "anon_mb", "available_mb", "cgroup_peak_mb")
    } == {
        "rss_mb": 51,
        "cgroup_mb": 123,
        "anon_mb": 50,
        "available_mb": 256,
        "cgroup_peak_mb": 200,
    }


def test_the_memory_is_read_only_where_linux_reports_it(linux: tuple[Path, Path]) -> None:
    proc, cgroup = linux
    assert watchdog._cgroup() == cgroup

    # A kernel before 6.8 has no memory.peak: the rest is read all the same.
    (cgroup / "memory.peak").unlink()
    reading = watchdog._memory(cgroup)
    assert reading is not None
    assert "cgroup_peak_mb" not in reading

    # Without the folder of the cgroup, or without /proc, there is nothing.
    shutil.rmtree(cgroup)
    assert watchdog._memory(cgroup) is None
    assert watchdog._cgroup() is None
    shutil.rmtree(proc)
    assert watchdog._cgroup() is None


def test_a_new_peak_is_logged_for_every_ten_mb_of_growth(linux: tuple[Path, Path]) -> None:
    status = linux[0] / "self" / "status"
    watch = watchdog._MemoryWatch()

    with structlog.testing.capture_logs() as logs:
        watch.check()
        # 56 MB: five more than the 51 MB of the first line.
        status.write_text("VmRSS: 55000 kB\n")
        watch.check()
        assert [entry["event"] for entry in logs] == ["memory peak"]

        # 61 MB: ten more.
        status.write_text("VmRSS: 60000 kB\n")
        watch.check()
        assert [entry["event"] for entry in logs] == ["memory peak", "memory peak"]
        assert logs[1]["rss_mb"] == 61


def test_a_limit_of_the_cgroup_that_is_hit_is_a_warning(linux: tuple[Path, Path]) -> None:
    events = linux[1] / "memory.events"
    # A process was killed for memory before this start: the first reading
    # says so.
    events.write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 1\n")
    watch = watchdog._MemoryWatch()

    with structlog.testing.capture_logs() as logs:
        watch.check()
        watch.check()
        # The high limit was hit twice since.
        events.write_text("low 0\nhigh 2\nmax 0\noom 0\noom_kill 1\n")
        watch.check()

    hits = [entry for entry in logs if entry["event"] == "memory limit reached"]
    assert [(entry["log_level"], entry.get("oom_kill"), entry.get("high")) for entry in hits] == [
        ("warning", 1, None),
        ("warning", None, 2),
    ]


def test_the_thread_of_the_pings_watches_the_memory(
    linux: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WATCHDOG_USEC", "200000")

    with structlog.testing.capture_logs() as logs:
        thread = watchdog.start()
        assert thread is not None
        try:
            assert wait_until(lambda: any(entry["event"] == "memory peak" for entry in logs))
        finally:
            watchdog.stop()
            thread.join(timeout=5)
