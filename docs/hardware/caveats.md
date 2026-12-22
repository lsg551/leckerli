# Caveats

- **Overheating**: The Raspberry Pi Zero 2 W can overheat easily, especially in
hot weather conditions – or just if you demand too much from it. It's important
to find the best balance between video stream performance and not letting the
Pi overheat to the point of throttling (or its death). I tried to tune the
camera settings to find a good balance, but you may want to
monitor the temperature of your Pi and adjust settings accordingly. Adding a
small **heatsink** or improving ventilation can help mitigate this issue.
- **Feeding mechanism**
- **Poor video quality**: the `rpicam-vid` parameters (especially bitrate,
width, height, framerate, horizontal/vertical flip etc.) can be tuned. See the
[`rpicam-vid` documentation](https://www.raspberrypi.com/documentation/computers/camera_software.html)
for the available options.