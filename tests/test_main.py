"""Tests for the console entry point."""

from __future__ import annotations

import pytest

from leckerli import main


def test_main_runs_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(main, "run", lambda: calls.append(True))

    main.main()

    assert calls == [True]


def test_main_reports_a_keyboard_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted() -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(main, "run", interrupted)

    with pytest.raises(SystemExit) as exit_info:
        main.main()

    assert exit_info.value.code == 130


def test_main_reports_unhandled_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> None:
        raise RuntimeError("nope")

    monkeypatch.setattr(main, "run", boom)

    with pytest.raises(SystemExit) as exit_info:
        main.main()

    assert exit_info.value.code == 1
