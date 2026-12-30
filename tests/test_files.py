from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from leckerli.lib.files import atomic_write_text


def test_the_text_is_on_the_disk_before_the_file_is_moved_into_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(os, "fsync", lambda descriptor: calls.append("fsync"))
    replace: Callable[[Path, Path], None] = os.replace

    def move(source: Path, target: Path) -> None:
        calls.append("replace")
        replace(source, target)

    monkeypatch.setattr(os, "replace", move)
    path = tmp_path / "settings.json"

    atomic_write_text(path, "{}")

    assert calls == ["fsync", "replace"]
    assert path.read_text() == "{}"
