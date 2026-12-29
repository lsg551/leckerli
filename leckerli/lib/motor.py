"""Rotate the servo that dispenses a treat."""

import time

import structlog
from gpiozero import Servo

log = structlog.get_logger(__name__)


class MockServo:
    """A servo for a computer without GPIO: it turns in the log only.

    It offers what `rotate` uses of a `gpiozero.Servo`, so that dispensing can
    be tried where no servo is attached (`leckerli serve --mock-servo`).
    """

    def __init__(self, pin: int, *, min_pulse_width: float, max_pulse_width: float) -> None:
        """Take the values the real servo gets, so that the settings are used the same way.

        Args:
            pin: The GPIO pin the servo would be connected to.
            min_pulse_width: Pulse width for the speed -1.0, in seconds.
            max_pulse_width: Pulse width for the speed 1.0, in seconds.
        """
        self.pin = pin
        self.min_pulse_width = min_pulse_width
        self.max_pulse_width = max_pulse_width
        self._value: float | None = None

    @property
    def value(self) -> float | None:
        """The speed of the servo, -1 to 1, or None when it is detached."""
        return self._value

    @value.setter
    def value(self, speed: float | None) -> None:
        self._value = speed
        if speed is not None:
            log.debug("mock servo turns", pin=self.pin, speed=speed)

    def detach(self) -> None:
        """Let the servo go, as the real one is let go after a turn."""
        self._value = None

    def close(self) -> None:
        """Nothing to release: there is no pin."""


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
