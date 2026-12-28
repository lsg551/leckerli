"""Rotate the servo that dispenses a treat."""

import time

from gpiozero import Servo


def rotate(
    speed: float,
    duration: float,
    *,
    pin: int,
    min_pulse_width: float,
    max_pulse_width: float,
) -> None:
    """Rotate a continuous-rotation servo.

    The servo is driven at 50 Hz with pulses between `min_pulse_width` and
    `max_pulse_width` (5-10% duty cycle for the usual 1-2 ms) and detached once
    the rotation is done. The values come from the settings of the device,
    because they differ between servos; `settings.Settings` has the defaults.

    Args:
        speed: Rotation speed in [-1.0, 1.0]. 0 stops, 1.0 is full clockwise and
            -1.0 full counterclockwise. Values outside the range are clamped.
        duration: How long to rotate, in seconds.
        pin: GPIO pin the servo is connected to.
        min_pulse_width: Pulse width for the speed -1.0, in seconds.
        max_pulse_width: Pulse width for the speed 1.0, in seconds.
    """
    servo = Servo(pin, min_pulse_width=min_pulse_width, max_pulse_width=max_pulse_width)
    try:
        servo.value = max(-1.0, min(1.0, speed))
        time.sleep(duration)
    finally:
        servo.detach()
        servo.close()
