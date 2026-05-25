#!/usr/bin/env python3
"""Broadcast an MJPEG stream from STDIN to any connected HTTP client.

USAGE
=====

    rpicam-vid -t 0 --width 640 --height 480 --framerate 15 --codec mjpeg --inline -o - | python camera.py

Open your browser at http://<ADDR>:<PORT> or embed the stream into HTML.
Note the environment variables below and set them according to your needs.

NOTES
=====

- The script can be managed by systemd socket activation and it will bind to
  systemd's fd 3.
- An alternative is to just let the backpressure of the OS pipe fill up when no
  client is connected so that `rpicam-vid` stops piping into stdin anyway...

For more details see https://github.com/lsg551/leckerli.
"""

from io import BufferedWriter
from datetime import datetime
from pathlib import Path
import sys
import socket
import threading
import time
import os

# --- connected HTTP clients and a lock to the array ---
clients: list[socket.socket] = []
lock = threading.Lock()

# NOTE: if systemd socket activation is used (fd 3), these will be ignored;
# otherwise ADDR and PORT provide defaults unless overridden by environment
# variables
ADDR = os.environ.get("ADDR", "0.0.0.0")
PORT = int(os.environ.get("PORT", 8090))

# --- allows capturing the stream to a file ---
RECORD_FLAG = Path("/tmp/camera_record")
RECORDINGS_DIR = Path(os.environ.get("XDG_VIDEOS_DIR", Path.home() / "Videos"))
MAX_RECORDING_LENGTH_SECONDS = int(
    os.environ.get("MAX_RECORDING_LENGTH_SECONDS", 60 * 5)
)
recording_started: datetime | None = None
current_file: BufferedWriter | None = None
file_lock = threading.Lock()

# --- JPEG magic bytes ---
JPEG_START_OF_IMG = b"\xff\xd8"
JPEG_END_OF_IMG = b"\xff\xd9"


def stream():
    """Read from STDIN until closed and broadcast JPEG packets to all clients."""
    buf = b""
    while True:
        with lock:
            has_clients = len(clients) > 0

        if not has_clients:
            time.sleep(0.1)
            buf = b""
            continue

        chunk = sys.stdin.buffer.read(4096)
        if not chunk:
            print("Stdin closed, exiting.")
            break
        else:
            buf += chunk

        frames, buf = extract_frames(buf)
        for frame in frames:
            broadcast_frame(frame)
            check_recording(frame)


def extract_frames(buf: bytes) -> tuple[list[bytes], bytes]:
    """Extract all complete JPEG frames from buf, returning (frames, remainder)."""
    frames = []
    while True:
        start = buf.find(JPEG_START_OF_IMG)
        end = buf.find(JPEG_END_OF_IMG, start + 2)
        if start == -1 or end == -1:
            break
        frames.append(buf[start : end + 2])
        buf = buf[end + 2 :]
    return frames, buf


def client_label(conn: socket.socket) -> str:
    """Return a best-effort label for a client socket."""
    try:
        ip, port = conn.getpeername()
        return f"{ip}:{port}"
    except OSError:
        return "<disconnected>"


def broadcast_frame(frame: bytes):
    """Send a single JPEG frame to all connected clients, pruning dead clients."""
    with lock:
        dead: list[socket.socket] = []
        for c in clients:
            try:
                c.sendall(
                    b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                )
            except Exception:
                dead.append(c)

        for c in dead:
            addr = client_label(c)
            clients.remove(c)
            c.close()
            print(f"Removed dead client {addr}")


def check_recording(frame: bytes):
    """Write the frame to a recording file if and until `RECORD_FLAG` is set."""
    global current_file
    global recording_started

    def stop():
        global current_file
        global recording_started
        if current_file is not None:
            current_file.close()
        current_file = None
        recording_started = None
        print("Recording stopped")

    with file_lock:
        if RECORD_FLAG.exists():
            if current_file is None:
                filename = RECORDINGS_DIR / f"leckerli-{int(time.time())}.mjpeg"
                os.makedirs(os.path.dirname(filename), exist_ok=True)
                current_file = open(filename, "wb")
                recording_started = datetime.now()
                print(f"Recording to {filename}")

            current_file.write(frame)

            if (
                recording_started
                and (datetime.now() - recording_started).total_seconds()
                > MAX_RECORDING_LENGTH_SECONDS
            ):
                stop()
        else:
            if current_file is not None:
                stop()


def handle(conn: socket.socket):
    """Send a HTTP response header for MJPEG content to the client and add the
    client to the client list."""
    try:
        conn.sendall(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: multipart/x-mixed-replace; boundary=frame\r\n\r\n"
        )
        with lock:
            clients.append(conn)
    except Exception as e:
        addr = client_label(conn)
        conn.close()
        print(f"Failed to connect with client {addr}: {e}")


def create_server(addr: str, port: int) -> tuple[socket.socket, tuple[str, int]]:
    """Create a new server for streaming MJPEG to its clients.

    If file descriptor 3 is present, the server is bound to this. This is the
    case when systemd socket activation is used.

    Args:
        addr (str): Preferred address the server should listend on.
        port (int): Prefereed port the server should listen on.

    Returns:
        tuple[socket.socket, tuple[str, int]]: The server socket and the
            `(addr, port)` it is actually listening on.
    """
    # NOTE: Accept systemd's socket (fd 3) if socket activation is used
    # OR create our own if not
    try:
        server = socket.fromfd(3, socket.AF_INET, socket.SOCK_STREAM)
        server.setblocking(True)
        addr, port = server.getsockname()
    except Exception:
        server = socket.socket()
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((addr, port))
        server.listen(5)
    return server, (addr, port)


if __name__ == "__main__":
    try:
        server, srv_addr = create_server(ADDR, PORT)
        print(f"Streaming on http://{srv_addr[0]}:{srv_addr[1]}")

        # start a single background thread that reads from STDIN and streams
        # to all connected clients
        threading.Thread(target=stream, daemon=True).start()

        # wait for new connections and run a short-lived thread to enqueue them
        while True:
            conn, client_addr = server.accept()
            ip, port = client_addr
            print(f"New client connected {ip}:{port}")
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    except (KeyboardInterrupt, SystemExit):
        print("Exiting.")
