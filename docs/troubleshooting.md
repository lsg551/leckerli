# Troubleshooting

## General Issues

### 1. No video stream (`/video` responds with `503`)

`/video` returns `503` when the server was started without a camera source.
Make sure you passed either `--camera` (native `picamera2`) or
`--camera-stdin` (read the MJPEG stream from stdin).

For the stdin variant, the camera has to be piped into the server:

```bash
rpicam-vid -t 0 --width 1296 --height 972 --low-latency=1 --nopreview \
  --framerate 24 --codec mjpeg --inline -o - | leckerli serve --camera-stdin
```

If `rpicam-vid` is missing, install the Raspberry Pi camera stack
(`sudo apt install rpicam-apps`).

### 2. `picamera2 is not available`

When using the native path (`leckerli serve --camera`), `picamera2` has to be
installed. It is provided by Raspberry Pi OS:

```bash
sudo apt install python3-picamera2
```

Because it is installed system-wide, run leckerli from a virtual environment
created with access to the system packages (`python3 -m venv
--system-site-packages`), or use the `--camera-stdin` stdin variant instead.

## Hardware-Related Issues

### 1. The Auger Is Clogged

During testing, I found that some dog treats cause clogging in the auger.
Break apart large treats before loading them.

### 2. Servo Not Responding

This can be due to several reasons:

- PWM is not enabled (see below).
- The servo's neutral point is not at a 7.5% duty cycle. Adjust the servo
  calibration in `leckerli/lib/motor.py`.
- The servo is not connected to the expected GPIO pin (default: GPIO18).

## Software-Related Issues

### 1. PWM is not enabled

If the servo does not move, PWM is probably not enabled. To quickly
troubleshoot this, run:

```bash
sudo dtoverlay pwm-2chan
```

and then run the failing command again.

Refer to the [installation guide](./software/installation.md) to fix this issue
permanently.

### 2. `Permission denied` when accessing the web interface

The default port is `8000`, which does not require elevated privileges. If you
changed it to a port below `1024` (e.g., `80`), the server has to run as root:

```bash
sudo leckerli serve --camera --port 80
```
