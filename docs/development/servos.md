# Servos

This document is for people like me, who did not study electronics or something
similiar, have very limited knowledge about servos, and just want to get things
working.

Controlling servos is not as straightforward as getting an LED to light up – at
least it wasn't for me. I didn't even know that multiple types of servos exist,
and initially bought the wrong type. Fine-tuning a specific servo to rotate
smoothly wasn't easy either.

!!! warning

    I barely know what I am doing. My knowledge about electronics, or more
    specifically, servos, is very limited. If you are an expert, know better or
    simply found a mistake, please be so kind and [open an issue]() to help
    improve this documentation.

## Basics

Servos are controlled via PWM, usually with a frequency of $50~\mathrm{Hz}$
($\hat{=}\, 20~\mathrm{ms}$ period). This means that the PWM signal
"updates" 50 times per second.

??? info "Why $50~\mathrm{Hz} = 20~\mathrm{ms}$?"

    Frequency and period (the duration of one cycle) are inversely related:
    $f = \frac{1}{T}$

    where:

    - $f$ is the frequency in Hertz (Hz)
    - $T$ is the period in seconds (s) (time for one complete cycle)

    This can be rearranged as:
    $T = \frac{1}{f}$

    So, for a frequency of $50~\mathrm{Hz}$ we get
    $T=\frac{1}{50~\mathrm{Hz}}=0.02~\mathrm{s}$

Each of these pulses has a certain width (the *pulse width*), which is measured
in milliseconds and determines the servo's behavior. For example, common servos
may:

- $1.0~\mathrm{ms}$ pules → full counterclockwise rotation
- $1.5~\mathrm{ms}$ pulse → center position / neutral
- $2.0~\mathrm{ms}$ pulse → full clockwise rotation 

To control a **continuous rotation servo**, this pulse width is modified (=PWM)
to control its speed and direction! This pulse width (at least for many
hobbyist servos) is between $1-2~\mathrm{ms}$, just like the example above.

Why this arbitrary seemingly range? This is not a physical law, but rather a
convention and/or consequence of the servo's internal electronics. The pulse
width is interpreted by the servo's internal electronics, and the motor is
positioned accordingly.

Now, another important concept is the **duty cycle**. The duty cycle refers to
the proportion of time the PWM signal is "high" (active) versus the total
period of the signal:

$$\text{duty cycle} = \frac{\text{pulse width}}{\text{PWM period}} \times 100$$

For a $1.5~\mathrm{ms}$ pulse at $50~\mathrm{Hz}$ ($20~\mathrm{ms}$ period)
we get: $\text{duty cycle} = \frac{1.5}{20} \times 100 = 7.5 \%$

With this information, we can convert the remaining pulse widths from the
example above to duty cycles:

| Pulse Width | Duty Cycle | Behaviour                      |
|:-----------:|:----------:|--------------------------------|
|   1.0 ms    |     5%     | Full counterclockwise rotation |
|   1.5 ms    |    7.5%    | Center position / neutral      |
|   2.0 ms    |    10%     | Full clockwise rotation        |

So, what's so special about the duty cycle? Why not just use the period in ms?

- **Pulse width**: the *absolute* duration the signal is high (in ms)
- **Duty cycle**: the fraction of the total PWM period that the signal is high (in %)

Essentially, using the duty cycle is more flexible, because it makes the
specified signal independent of the PWM frequency. And likely other reasons
I am not aware of. However, I think it's quite confusing, because 0-100% does
NOT control the rotational speed. Instead, we have to remember:

- Stop at 7.5% duty cycle
- Go faster clockwise with >7.5%
- Go faster counterclockwise with <7.5%
- **But** not everything from 0-100% is useable...

Still, most software libraries expect the duty cycle, so nothing we can do
about it. Fortunately, end users do not have to worry about this, as Leckerli
just maps an arbitrary speed value from $[-100,100]$ (or $[-1.0,1.0]$) to the
correct duty cycle, capping it to the servo's supported range.