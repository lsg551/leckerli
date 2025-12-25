use rppal::pwm::{Channel, Pwm};
use std::time;

const HERTZ: f64 = 50.0;
// const MIN_PERIOD: time::Duration = time::Duration::from_micros(1000); // 1ms
// const HALT_PERIOD: time::Duration = time::Duration::from_micros(1500); // 1.5ms
// const MAX_PERIOD: time::Duration = time::Duration::from_micros(2000); // 2

/// Maps speed [-1.0, 1.0] to duty cycle.
/// - -1 => full counter-clockwise
/// - 0 => stop
/// - 1 => full clockwise
fn speed_to_dutycycle(speed: f32) -> f64 {
    let clamped = speed.clamp(-1.0, 1.0);

    0.075 + (clamped as f64 * 0.025)
}

/// Rotate the servo at the given `speed` (arbitrary value between [-1.0,1.0])
/// for the given `duration`.
pub fn rotate(speed: f32, duration: time::Duration) {
    // https://docs.rs/rppal/0.22.1/rppal/pwm/index.html
    // for models before Raspberry Pi 5:
    // GPIO 18 (PWM) ==> Pwm0
    let pwm = Pwm::with_frequency(
        Channel::Pwm0,
        HERTZ,
        speed_to_dutycycle(speed),
        rppal::pwm::Polarity::Normal,
        true,
    )
    .unwrap();

    std::thread::sleep(duration);
    let _ = pwm.disable();
}
