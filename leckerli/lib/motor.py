"""Rotate the servo that dispenses a treat."""

import time

from gpiozero import Servo

SERVO_PIN = 18


def rotate(speed: float, duration: float, *, pin: int = SERVO_PIN) -> None:
    """Rotate a continuous-rotation servo.

    The servo is driven at 50 Hz with 1-2 ms pulses (5-10% duty cycle) and
    detached once the rotation is done.

    Args:
        speed: Rotation speed in [-1.0, 1.0]. 0 stops, 1.0 is full clockwise and
            -1.0 full counterclockwise. Values outside the range are clamped.
        duration: How long to rotate, in seconds.
        pin: GPIO pin the servo is connected to.
    """
    servo = Servo(pin)
    try:
        servo.value = max(-1.0, min(1.0, speed))
        time.sleep(duration)
    finally:
        servo.detach()
        servo.close()
