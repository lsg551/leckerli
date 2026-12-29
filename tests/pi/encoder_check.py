"""Check on a Raspberry Pi whether the camera can record H.264 next to the live stream.

Leckerli streams JPEG frames that `capture_file` makes one by one. A recording
is to use the hardware H.264 encoder of the camera at the same time. This
script measures the two together: how many frames per second the live stream
keeps while the encoder runs, how busy the processor is, how much memory the
process takes, and what the video files hold in the end. The second recording
shows that the encoder can be started again while the camera keeps running.

The script changes nothing on the Pi. The two video files it makes stay in the
folder it prints, so that they can be played on a phone.

It goes once a recording has been made on a Pi and its numbers are written
down, next to the memory limits of the service unit
(`leckerli/data/leckerli.service`). What `pyproject.toml`, `AGENTS.md` and
`docs/development/index.md` say about it goes with it.

Run it on the Pi, while nothing else uses the camera:

    sudo systemctl stop leckerli
    python3 encoder_check.py
    sudo systemctl start leckerli
"""

# WARNING: This is a throwaway script that will be removed once the feature is
# stabilised.

from __future__ import annotations

import contextlib
import io
import os
import resource
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# libcamera prints only errors, as the service unit asks it to.
os.environ.setdefault("LIBCAMERA_LOG_LEVELS", "*:ERROR")

# The pictures of the live stream of leckerli.
SIZE = (1296, 972)
# How long each measurement runs, in seconds.
SECONDS = 5
# The top rate of a recording of the server: `VIDEO_BITRATE` in
# leckerli/lib/camera.py. The two must stay the same, as this script is to
# take the path of the server.
BITRATE = 3_000_000


def measure(picam2: Any, seconds: float) -> tuple[float, float]:
    """Capture JPEG frames as the server does, for `seconds` seconds.

    Args:
        picam2: The camera, started.
        seconds: How long to capture.

    Returns:
        The frames per second, and the processor load: the processor seconds
        used per second that passed, so 1.0 is one busy core.
    """
    cpu_start, wall_start, frames = time.process_time(), time.monotonic(), 0
    while time.monotonic() - wall_start < seconds:
        picam2.capture_file(io.BytesIO(), format="jpeg")
        frames += 1
    wall = time.monotonic() - wall_start
    return frames / wall, (time.process_time() - cpu_start) / wall


def describe(path: Path) -> str:
    """Give what a video file holds.

    PyAV reads the file. It is the library the camera library uses to write
    such files, and it comes with it on the Pi.

    Args:
        path: The video file.

    Returns:
        The picture format, the size, the number of frames, the length and the
        size of the file.
    """
    import av

    with av.open(str(path)) as video:
        stream = video.streams.video[0]
        frames = sum(1 for packet in video.demux(stream) if packet.size > 0)
        if video.duration is None:
            return f"{path.name} holds {frames} frames and has no length"
        seconds = video.duration / 1_000_000
        codec = stream.codec_context
        size = path.stat().st_size
        return (
            f"{codec.name} {codec.width}x{codec.height}, {frames} frames in {seconds:.1f} seconds "
            f"({frames / seconds:.1f} frames per second), {_megabytes(size)}"
        )


def _megabytes(size: int) -> str:
    """Give a file size in megabytes, or in kilobytes while it is small."""
    if size < 100_000:
        return f"{size / 1_000:.0f} KB"
    return f"{size / 1_000_000:.1f} MB"


def stop_encoder(picam2: Any, encoder: Any) -> None:
    """Stop one encoder, on every version of picamera2.

    Older versions stop the only encoder without an argument.
    """
    try:
        picam2.stop_encoder(encoder)
    except TypeError:
        picam2.stop_encoder()


def main() -> int:
    """Measure the live stream alone and next to the encoder, and report.

    Returns:
        0 when everything ran, 1 otherwise.
    """
    try:
        import picamera2
        from picamera2.encoders import H264Encoder
        from picamera2.outputs import PyavOutput
    except ImportError as error:
        print(f"This script needs picamera2 on a Raspberry Pi: {error}")
        return 1
    version = getattr(picamera2, "__version__", "an unknown version")
    print(f"picamera2 {version}, Python {sys.version.split()[0]}")
    try:
        import av

        print(f"PyAV {av.__version__}")
    except ImportError:
        print("The av module (PyAV) is missing. picamera2 needs it to write mp4 files.")
        print("It normally comes with python3-picamera2: sudo apt install python3-av")
        return 1

    folder = Path(tempfile.mkdtemp(prefix="leckerli-encoder-"))
    picam2 = picamera2.Picamera2()
    try:
        picam2.configure(picam2.create_video_configuration(main={"size": SIZE, "format": "YUV420"}))
        picam2.start()
        time.sleep(2)  # the exposure settles

        frames, load = measure(picam2, SECONDS)
        print(f"live stream alone:      {frames:5.1f} frames per second, {load:4.2f} cores busy")

        for number in (1, 2):
            # The name and the arguments are those of the server (see
            # `cli._build_frame_source`), so that this check takes its path.
            path = folder / f"recording-{number}.mp4.part"
            encoder = H264Encoder(bitrate=BITRATE)
            picam2.start_encoder(encoder, PyavOutput(str(path), format="mp4"))
            frames, load = measure(picam2, SECONDS)
            stop_encoder(picam2, encoder)
            print(f"recording {number}: {frames:5.1f} frames per second, {load:4.2f} cores busy")
            print(f"recording {number}: {describe(path)}")

        memory = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        print(f"memory used at most:    {memory:.0f} MB")
    except Exception as error:  # noqa: BLE001 - the script reports any failure and stops
        print(f"FAILED: {error!r}")
        print("Is something else using the camera?")
        print("Stop the leckerli service and close other camera programs.")
        return 1
    finally:
        # Closing the camera must not hide the error that ended the run.
        for closing in (picam2.stop, picam2.close):
            with contextlib.suppress(Exception):
                closing()

    print(f"The two video files are in {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
