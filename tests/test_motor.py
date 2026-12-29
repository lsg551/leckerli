from __future__ import annotations

from typing import ClassVar

import pytest
import structlog

from leckerli.lib import motor


class FakeServo:
    """Stands in for `gpiozero.Servo`."""

    instances: ClassVar[list[FakeServo]] = []
    # A broken servo refuses to turn; it stands in for a GPIO error.
    broken: ClassVar[bool] = False

    def __init__(self, pin: int, *, min_pulse_width: float, max_pulse_width: float) -> None:
        self.pin = pin
        self.min_pulse_width = min_pulse_width
        self.max_pulse_width = max_pulse_width
        self._value: float | None = 0.0
        self.values: list[float] = []
        self.detached = False
        self.closed = False
        self.instances.append(self)

    @property
    def value(self) -> float | None:
        return self._value

    @value.setter
    def value(self, new: float | None) -> None:
        if new is not None:
            if self.broken:
                raise RuntimeError("gpio is busy")
            self.values.append(new)
        self._value = new

    def detach(self) -> None:
        self.detached = True
        self.value = None

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def servos(monkeypatch: pytest.MonkeyPatch) -> list[FakeServo]:
    """Replace the real servo and the waiting.

    Returns:
        The servos the test creates, in order of creation.
    """
    monkeypatch.setattr(motor, "Servo", FakeServo)
    monkeypatch.setattr(motor.time, "sleep", lambda seconds: None)
    FakeServo.instances.clear()
    FakeServo.broken = False
    return FakeServo.instances


def test_rotate_clamps_the_speed_and_stops_the_servo(servos: list[FakeServo]) -> None:
    motor.rotate(5.0, 0.0, pin=17, min_pulse_width=0.0006, max_pulse_width=0.0024)

    servo = servos[0]
    # The calibration of the servo reaches the servo unchanged.
    assert (servo.pin, servo.min_pulse_width, servo.max_pulse_width) == (17, 0.0006, 0.0024)
    assert servo.values == [1.0]
    assert servo.detached
    assert servo.closed


def test_rotate_stops_the_servo_even_when_it_fails(servos: list[FakeServo]) -> None:
    FakeServo.broken = True

    with pytest.raises(RuntimeError, match="gpio is busy"):
        motor.rotate(1.0, 0.0, pin=18, min_pulse_width=0.001, max_pulse_width=0.002)

    assert servos[0].detached
    assert servos[0].closed


def test_the_mock_servo_turns_in_the_log_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(motor, "Servo", motor.MockServo)
    monkeypatch.setattr(motor.time, "sleep", lambda seconds: None)

    with structlog.testing.capture_logs() as logs:
        motor.rotate(1.0, 2.0, pin=18, min_pulse_width=0.001, max_pulse_width=0.002)

    assert [(entry["event"], entry["pin"], entry["speed"]) for entry in logs] == [
        ("mock servo turns", 18, 1.0)
    ]
