#!/usr/bin/env bash

set -eu -o pipefail -o errtrace

# ==================== Constants ====================

REPO="https://github.com/lsg551/leckerli"

GREEN="\e[0;32m"
RED="\e[0;31m"
NC="\e[0m" # No Color

# ==================== Utilities ====================

IDX=0

# cross echoes a red error cross.
function cross {
    echo -ne "\e[0;31m✘\e[0m"
}

trap 'echo -e " $(cross) \e[0;31mError in line $LINENO\e[0"; exit $?;' ERR

# check echoes a green checkmark.
function check {
    echo -ne "\e[0;32m✔\e[0m"
}

# ==================== Pre-checks ====================

# Check if the script is run as root
if [ "$EUID" -ne 0 ]; then
  echo "${RED}This script must run with sudo privilges.${NC}"
  exit 1
fi

# Check if the architecture is ARM64, 32-bit would not be supported; the
# Raspberry Pi Zero W (first gen) is 32-bit only
if [ "$(uname -m)" != "aarch64" ]; then
    echo "Please use a 64-bit ARM system. 32-bit is currently not supported."
    echo "Note: Install manually to make it work on 32-bit systems."
    exit 1
fi

# ========== Update / Upgrade System ==========

echo -n "[$((++IDX))] Updating system..."
apt-get update -y
apt-get upgrade -y
echo " $(check)"

# ========== Install tools ==========

echo -ne "[$((++IDX))] Installing curl..."
if ! command -v curl >/dev/null 2>&1; then
    apt-get -qq install -y curl
fi
echo " $(check)"

# NOTE: the login banner (the MOTD) ships inside the wheel and is installed
# together with the service by `leckerli service install` below.

# ========== Enable PWM ==========

echo -ne "[$((++IDX))] Enabling PWM..."
if ! ls /dev | grep -q pwm; then
    # edit /boot/firmware/config.txt to enable PWM permanently
    echo "dtoverlay=pwm-2chan" >> /boot/firmware/config.txt
    # for this session, enable temporarily to avoid reboot
    dtoverlay pwm-2chan
fi
echo " $(check)"

# ========== Install Leckerli ==========

echo -ne "[$((++IDX))] Installing python3-picamera2, python3-gpiozero and python3-venv..."
apt-get -qq install -y python3-picamera2 python3-gpiozero python3-venv
echo " $(check)"

echo -ne "[$((++IDX))] Installing leckerli into /opt/leckerli..."
WHEEL_URL="$REPO/releases/latest/download/leckerli-py3-none-any.whl"
python3 -m venv --system-site-packages /opt/leckerli
/opt/leckerli/bin/pip -q install --upgrade pip
/opt/leckerli/bin/pip -q install "$WHEEL_URL"
echo " $(check)"

echo -ne "[$((++IDX))] Installing and starting the leckerli service..."
/opt/leckerli/bin/leckerli service install
echo " $(check)"

# ========== Finalize ==========

echo -e "${GREEN}Installation completed!${NC}"
echo -e "Everything should be up and running now. The web interface is available at:"
echo -e "    http://leckerli.local:8000"
echo -e "If you have any issues, please check the docs..."
