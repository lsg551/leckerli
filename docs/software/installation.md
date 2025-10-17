# Installation

## TL;DR

The installation process is designed to be as simple as possible.
When you have a fresh Raspberry Pi OS (64-bit) installation, it should be
enough to run the following command in your terminal:

```bash
curl https://rawgit.com/lsg551/leckerli/main/install.sh | sudo bash -x
```

This should install everything + start all services in the background[^1].
When everything went as planned, you should be able to access the web interface
at [`http://leckerli.local`](http://leckerli.local) (or the IP address / mDNS
name of your Raspberry Pi, _if_ you chose a different hostname).

[^1]: Actually, [`mediamtx`](https://github.com/bluenviron/mediamtx) and the
    `leckerli` binary will be started as systemd services.

## Detailed Installation Instructions

The rest of this document describes the installation process in more detail,
including instructions for installing the Raspberry Pi OS itself in the first
place.

### 1. Prepare Raspberry Pi OS

!!! failure "32 vs 64 bit"

    The installer script does not support 32-bit Raspberry Pi OS,
    simply because it defaults to the 64-bit versions of all dependencies.
    Make sure to install the 64-bit version of Raspberry Pi OS.

You can either

- use the [Raspberry Pi Imager](https://www.raspberrypi.com/software/) (**recommended**)
- or install Raspberry Pi OS / any other compatible OS manually (f.e.,
  [Fedora](https://docs.fedoraproject.org/en-US/quick-docs/raspberry-pi/)).

=== "Raspberry Pi Imager"

    1. Insert the microSD card into your computer.
    1. Download and install the [Raspberry Pi Imager](https://www.raspberrypi.com/software/)
       on your computer.
    1. Open the Raspberry Pi Imager and select your Raspberry Pi model.
    1. Choose the OS `Choose OS` > `Raspberry Pi OS (other)` > `Raspberry Pi OS
       Lite (64-bit)`.
    1. Select your microSD card as the storage device and click `Next`.

    Now, you will be prompted to configure some settings (→ `Edit Settings`)
    before writing the OS to the microSD card. It's highly recommended to use
    the following settings:

    - Tab `General`:
        - Set a hostname: enable the checkbox and enter `leckerli` as the
          hostname. If your network supports mDNS (very likely), you will be
          able to access the web interface at `http://leckerli.local` later on,
          instead of having to look up the IP address of your Raspberry Pi.
        - Preferably, choose your own username and password (do not forget them!).
        - Configure the WIFI settings. Enter its name (SSID) and password. This
          is especially important if the OS is headless (_Lite_ version), because
          once the OS is installed, you won't be able to configure the WIFI
          settings (easily), without being able to access the terminal.
    - Tab `Services`:
        - If you do NOT plan to connect the Raspberry Pi via HDMI to a monitor,
          enable `SSH` (otherwise, you won't be able to access the terminal).   
    - Tab `Options`:
        - Disable `Activate Telemetry`. This is not necessary for the
          installation, but preferable for privacy reasons.

    Of course, if you know what you're doing and have reasons to do so, choose
    different settings (f.e., a different hostname).

=== "Manual"

    !!! warning 

        If you install a different OS than Raspberry Pi OS, you might need to
        install some dependencies manually later on, or specific hardware
        support might be missing (f.e., for the camera module).




### 2. Run the Installer Script

??? success "Prerequisites"

    Before you proceed with this step, make sure you have the following
    prerequisites:

    - Camera module attached to the Raspberry Pi
    - Servo connected


First, connect to your Raspberry Pi, either physically via monitor, keyboard
and mouse, or via SSH (if you enabled SSH during the OS installation):

```bash
ssh leckerli.local
```

Now, you will want to run the installer script:

```bash
curl https://rawgit.com/lsg551/leckerli/main/install.sh | sudo bash -x
```

It will install necessary dependencies, fetch the correct binary, configure
system and application settings, and start the services in the background as
systemd service units (`mediamtx.service` and `leckerli.service`). Both will
restart automatically on boot.

Note that the script must run as root (hence the `sudo`). This is required
to install packages and configure system settings.

### 3. Verify the Installation

When everything went as planned, you should be able to access the web interface
at [`http://leckerli.local`](http://leckerli.local). Of course,
`leckerli.local` will only work if you set the hostname to `leckerli` during
the OS installation and your network supports mDNS. Otherwise, you will have to
look up the IP address of your Raspberry Pi and use that instead.

**Verify that both the video stream and the servo control are working.**

If this does not work, first check if both services are running.
From the commandline, you can check the status of the services. Both should be
active (running).

```bash
systemctl status mediamtx.service
systemctl status leckerli.service
```

**If one of them is not running, something went wrong during the installation
process, please open an issue on
[GitHub](https://github.com/lsg551/leckerli/issues/new).**

If you experience any other issues, e.g. the camera stream quality is bad or,
the servo does not move, or the auger clogs, please also refer to the
[Troubleshooting](../troubleshooting.md) guide.
