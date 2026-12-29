"""Writing files so that an interruption leaves them whole."""

from __future__ import annotations

import os
from pathlib import Path


def atomic_write_text(path: Path, text: str) -> None:
    """Write a text file whole.

    A power cut leaves the old file or the new one, never half of it: the text
    goes to a second file that is then moved into place.

    Args:
        path: The file to write.
        text: What the file holds afterwards.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text)
    os.replace(temporary, path)
