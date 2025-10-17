# Assembly

The assembly is relatively straightforward. But yp

!!! warning

    If something is not fitting, your components are either not compatible
    (please report an issue) or you made a mistake during assembly (review the
    steps below).



## Wiring Diagram



Use electrical tape and/or hot glue to secure various components, especially cables that might get stuck in the servo motor / auger.


## Powering

### Raspberry Pi

Despite batteries and HATs, we usually have a few options to power a
Raspberry Pi:

- Via the micro-USB port (5V)
- Via the GPIO pins (5V)

The latter is discouraged, as it bypasses the Pi's power management
circuitry. 


### Servo