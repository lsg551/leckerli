# Troubleshooting

## General Issues

### 1. Servo Not Responding

This can be due to several reasons:

## Hardware-Related Issues

### 1. The Auger Is Clogged

During testing, I found that a lot of dog treats cause clogging in

## Software-Related Issues

### 1. `thread 'main' panicked at src/hardware/servo.rs:34:6: […] No such file or directory`

```
thread 'main' panicked at src/hardware/servo.rs:34:6:
called `Result::unwrap()` on an `Err` value: Io(Os { code: 2, kind: NotFound, message: "No such file or directory" })
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace
````

If this error occurs, PWM is not enabled on your Raspberry Pi. To quickly
troubleshoot this, run:

```bash
sudo dtoverlay pwm-2chan
```

and then run the failing command again.

Refer to the [installation guide](./software/installation.md) to fix this issue
permanently.

### 2. `thread 'main' panicked at src/web/api.rs:21:72: […] Permission denied`

```
thread 'main' panicked at src/web/api.rs:21:72:
called `Result::unwrap()` on an `Err` value: Os { code: 13, kind: PermissionDenied, message: "Permission denied" }
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace
```

If this error occurs, you likely ran `leckerli serve` without escalating privileges.
Please run the command with `sudo`:

```bash
sudo leckerli serve
```

This is necessary because the default port used by the web server is port 80, which
requires elevated privileges. If you want to run the server without `sudo`, you can
change the port with the `--port` option to a port number greater than 1024, e.g.,

```bash
leckerli serve --port 8080
```
