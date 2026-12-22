# Bill of Materials (BOM)

!!! note "Legend"

    🖨️ 3d printed parts • ⚙️ mechanical parts & screws • ⚡️ electronics • 🧰 tools

| Name                       | Cat. | Qty. | €/pt.     | Description                                                                                                                                                          | Files |
|----------------------------|----------|------|-----------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------|-------|
| Main housing               | 🖨️      | 1    |           | the case, one big piece                                                                                                                                              |       |
| Storage bay separator      | 🖨️      | 1    |           | tiny rectangular piece preventing treats from falling onto the screw conveyor                                                                                        |       |
| Coupler                    | 🖨️      | 1    |           | Connects the screw conveyor with the servo motor                                                                                                                     |       |
| Top cover (a, b)           | 🖨️      | 1    |           | Top cover of the main housing                                                                                                                                        |       |
| Ceiling mount              | 🖨️      | 1    |           | Adaptor which allows to mount the entire thing to a ceiling                                                                                                          |       |
| Raspberry Pi Zero W 2      | ⚡️       | 1    |           |                                                                                                                                                                      |       |
| Wide angle camera[^1]          | ⚡️       | 1    |           |                                                                                                                                                                      |       |
| Servo motor **FS5103R**    | ⚡️       | 1    |           | <font color=tomato>IMPORTANT</font>: Make sure you got a **CONTINUOUS** servo motor, NOT a **positional** one. Otherwise, the servo motor won't be able to spin 360˚ |       |
| 5V 3A UBEC                 | ⚡️       | 1    |           | Voltage regulator, provides stable output for the servo.                                                                                                             |       |
| 12V Power supply           | ⚡️       | 1    |           | Should output 12V 5A                                                                                                                                                 |       |
| "Power to Micro-USB" cable | ⚡️       | 1    |           | Simple micro-USB cable with one open end[^2]                                                                                                                                                 |       |
| DC Jack                    | ⚙️       | 1    | 0.50      | 5.5 x 2.1 mm; used to connect the power supply to the main housing                                                                                                   |       |
| Ball bearing               | ⚙️       | 1    |           | 8 x 22 x 7 mm (inner,outer,width); used to mount the screw conveyor shaft                                                                                            |       |
| Threaded inserts for PLA   | ⚙️       | 4    |           | M3 with ~ 5.7mm height; used to screw the cover onto the main housing                                                                                                |       |
| M3x? screw                 | ⚙️       | 1    |           | used to screw the coupler cover into the coupler                                                                                                                     |       |
| M2x? screw                 | ⚙️       | 4    |           | used to connect the servo's adapter to the coupler                                                                                                                   |       |
| Rubber band                | ⚙️       | 2    |           |                                                                                                                                                                      |       |
| Screw driver               | 🧰       | n/a  |           | for the various screws                                                                                                                                               |       |
| Wiring tools               | 🧰       | n/a  |           | wire stripper, soldering iron, heat shrink tubing, etc; whatever you need                                                                                            |       |
| Hot glue / electrical tape | 🧰       | n/a  |           | to fix parts to the main housing                                                                                                                                     |       |
| **Total**                  |          |      | **~ 50€**[^3] |                                                                                                                                                                      |       |




All together, this should not consume more than a 1 kg roll of filament. PLA is
perfectly fine for this project.

[^1]: Raspberry Pi OS has a few [requirements for camera modules](https://www.raspberrypi.com/documentation/accessories/camera.html). My cheap knock-off camera worked perfectly fine though.
[^2]: Simply search for "Power to Micro-USB cable". This fill yield standard
      micro-USB cables, but with one end cut off, exposing the red and black
      wires. For why this is needed, see the [Powering the Raspberry Pi](assembly.md#raspberry-pi)
      section.
[^3]: Estimated; subject to change. German price level.
