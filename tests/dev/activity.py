"""Write sample dispenses into the activity log, to try the activity page.

Usage:

    uv run python tests/dev/activity.py [--if-missing] [FOLDER] [DAYS]

Every day of the last DAYS days (366 by default) gets between no and twelve
treats, chosen from a fixed seed so that the graph looks the same at every
run. The events are appended to the log that is there; Leckerli only appends
to it. With --if-missing a log that is there is left alone: `just dev` writes
a log for a new device, so that the activity page has something to show.
Without FOLDER the data folder of the user is used, where the server of
`just dev` keeps the log.
"""

from __future__ import annotations

import argparse
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

from leckerli.activity import DISPENSE, Activity
from leckerli.settings import default_data_dir

# How many treats a day has, as often as it is named here.
_TREATS_A_DAY = (0, 0, 0, 0, 1, 1, 2, 3, 4, 6, 9, 12)


def write(path: Path, days: int) -> int:
    """Log dispenses over the last `days` days.

    Args:
        path: The activity log.
        days: How many days back the first dispense lies.

    Returns:
        How many treats were logged.
    """
    chance = random.Random(5)
    activity = Activity(path)
    now = datetime.now(UTC).replace(microsecond=0)
    treats = 0
    for ago in range(days, -1, -1):
        day = now - timedelta(days=ago)
        for _ in range(chance.choice(_TREATS_A_DAY)):
            activity.record(
                DISPENSE,
                by="program" if chance.random() < 0.2 else "page",
                at=day - timedelta(minutes=chance.randrange(15 * 60)),
            )
            treats += 1
    return treats


if __name__ == "__main__":
    arguments = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    arguments.add_argument("folder", nargs="?", type=Path, default=default_data_dir())
    arguments.add_argument("days", nargs="?", type=int, default=365)
    arguments.add_argument(
        "--if-missing", action="store_true", help="leave a log that is there alone"
    )
    options = arguments.parse_args()
    path = options.folder / "activity.jsonl"
    if options.if_missing and path.exists():
        print(f"The activity log is there and is left alone: {path}")
    else:
        print(f"{write(path, options.days)} treats are in {path}")
