"""Write sample recordings, to try the recordings page without a camera.

Each sample is what the server writes: the video, a preview picture and the
details, all named the way the server names them. FFmpeg makes the videos
from coloured test patterns.

Usage:

    uv run python tests/dev/samples.py [FOLDER] [NUMBER]

Without FOLDER the recordings folder of the user is used, where the server
of `just dev` looks for them.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from leckerli.server.recorder import Kind, recording_name, recording_start
from leckerli.settings import default_recordings_dir

# FFmpeg's sources of moving pictures; each looks different, so the boxes on the
# page can be told apart.
PATTERNS = ("testsrc2", "mandelbrot", "smptebars", "rgbtestsrc", "testsrc", "yuvtestsrc")


def write(folder: Path, number: int) -> None:
    """Write `number` sample recordings into `folder`, as if they were made over the last days.

    Args:
        folder: The recordings folder.
        number: How many samples to write.
    """
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    for index in range(number):
        started = now - timedelta(hours=2 * index, minutes=index)
        name = recording_name(started)
        video = folder / f"{name}.mp4"
        seconds = 4 + 2 * (index % 4)
        pattern = PATTERNS[index % len(PATTERNS)]
        subprocess.run(
            (
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"{pattern}=size=640x480:rate=15",
                "-t",
                str(seconds),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-b:v",
                "3M",
                str(video),
            ),
            check=True,
        )
        subprocess.run(
            (
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(video.with_suffix(".jpg")),
            ),
            check=True,
        )
        details = folder / f"{name}.json"
        details.write_text(
            json.dumps(
                {
                    "started": recording_start(name).isoformat(),
                    "seconds": seconds,
                    "kind": Kind.MANUAL if index % 3 == 2 else Kind.DISPENSE,
                },
                indent=2,
            )
            + "\n"
        )
    print(f"{number} sample recordings are in {folder}")


if __name__ == "__main__":
    try:
        write(
            Path(sys.argv[1]) if len(sys.argv) > 1 else default_recordings_dir(),
            int(sys.argv[2]) if len(sys.argv) > 2 else 6,
        )
    except FileNotFoundError:
        sys.exit("FFmpeg is needed to make the videos: https://ffmpeg.org")
    except subprocess.CalledProcessError as error:
        sys.exit(f"FFmpeg could not make a video: {error}")
