"""Writing files so that an error while writing leaves the old file as it was."""

from __future__ import annotations

import os
from pathlib import Path


def atomic_write_text(path: Path, text: str) -> None:
    """Write a text file whole.

    An error while writing leaves the old file as it was: the text goes to a
    second file that is then moved into place.

    Args:
        path: The file to write.
        text: What the file holds afterwards.

    Raises:
        OSError: If the file cannot be written. The old file stays as it was.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text)
    os.replace(temporary, path)
