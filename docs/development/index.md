# Development

This page provides a brief introduction of how the application works and is
deployed onto the edge device.

The application is a small Python package (`leckerli`). Its camera stream is
produced by the native [picamera2](https://datasheets.raspberrypi.com/camera/picamera2-manual.pdf)
API, encoded to MJPEG, and forwarded to all connected HTTP clients by the
leckerli web server. The same server hosts the static web interface and the
dispense API.

The camera is only active while someone is watching: the stream starts when the
first client connects to `/video` and stops again 15 seconds after the last one
disconnects (`--camera-idle-timeout`). This keeps the small Pi cool and idle
when nobody is looking.

Frames are fanned out to browsers as a `multipart/x-mixed-replace` MJPEG
response at `/video`, which `index.html` embeds directly:

```html
<img id="stream" src="/video" alt="Camera stream">
```

MJPEG was chosen over MediaMTX/WebRTC because the latter was too heavy for the
little Pi Zero and ran out of RAM within minutes. The simple MJPEG broadcast is
good enough and keeps the latency acceptable.

## CLI

```bash
leckerli serve [--camera | --camera-stdin] [--camera-idle-timeout SECONDS]
leckerli service {install,uninstall,status}
leckerli --version
```

- `--camera` streams from the native picamera2 camera (on demand). The camera is
  opened once at startup so that a missing or busy camera fails fast.
- `--camera-stdin` reads an MJPEG stream from stdin. This is for debugging only:
  an external pipe cannot be paused per viewer, so it always reads.
- `leckerli service install` renders `leckerli/data/leckerli.service` (from the
  package) and enables it. It must run as root.

Every option can also be set through the environment; an explicit command line
flag always wins:

| Option                  | Environment variable           |
|-------------------------|--------------------------------|
| `--addr`                | `LECKERLI_ADDR`                |
| `--port`                | `LECKERLI_PORT`                |
| `--camera-idle-timeout` | `LECKERLI_CAMERA_IDLE_TIMEOUT` |
| `--log-level`           | `LECKERLI_LOG_LEVEL`           |
| `--log-format`          | `LECKERLI_LOG_FORMAT`          |

## Logging

Logging goes to stderr through [structlog](https://www.structlog.org/). The
format is chosen automatically: colourised key/value text when stderr is a
terminal, JSON when it is redirected (so `journalctl -u leckerli -o cat` yields
parseable records). Use `--log-format text|json` to force one of them.

```json
{"event": "starting leckerli", "level": "info", "version": "0.1.0", "port": 8000}
```

## Working on it

The version is derived from git tags by `setuptools-scm`; there is no static
version field. Tag a release with `git tag v0.1.0` and the wheel, the
`--version` output and the startup log all report `0.1.0`. Between tags the
version is a development version like `0.0.1.dev21`.

Python 3.12 or newer is required (the Pi Zero 2 W on Raspberry Pi OS Trixie
runs 3.13, which is what CI measures coverage on).

```bash
uv sync          # create/update the virtualenv
make check       # ruff format + ruff check + ty check + pytest
make lint        # formatting and linting only
make typecheck   # ty only
make test        # pytest
make coverage    # pytest with a coverage report
make build       # wheel and sdist into dist/
```

The test suite (`tests/`) uses fake camera and frame sources, so it runs without
any Raspberry Pi hardware. CI runs it against every supported Python version in
parallel, checks linting and types against the oldest one, and builds the wheel.

## Running locally

```bash
uv run leckerli serve --camera -p 8000
```

For testing without a camera, pipe a synthetic stream in:

```bash
rpicam-vid -t 0 --width 1296 --height 972 --low-latency=1 --nopreview \
  --framerate 24 --codec mjpeg --inline -o - | uv run leckerli serve --camera-stdin -p 8000
```

Then open <http://localhost:8000/>. Without a camera source, the server still
serves the web interface, but `/video` responds with `503`.
