from __future__ import annotations

import socket
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog

from leckerli import watchdog
from tests.helpers import wait_until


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
