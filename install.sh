#!/usr/bin/env bash

# -e … fail fast
# -u … treat unset variables as errors
# -o pipefail … fail if any command in a pipeline fails
# -p errtrace … ensure ERR is captured in invoked functions etc.
set -eu -o pipefail -o errtrace

# ==================== Constants ====================

REPO="https://github.com/lsg551/leckerli"

GREEN="\e[0;32m"
# BOLD="\e[22m"
# UNDERLINE="\e[22m"
RED="\e[0;31m"
NC="\e[0m" # No Color
CHECK_MARK="${GREEN}✔${NC}"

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

# Convenience function to download binaries from GitHub Releases API
# $1: repository owner
# $2: repository name
# $3 (optional): asset name filter (e.g., "linux_arm64.tar.gz")
#
# Example:
#   curl_pkg "mikefarah" "yq" | tar xz
function curl_pkg() {
    curl -s https://api.github.com/repos/$1/$2/releases/latest \
    | jq -r '.assets[].browser_download_url | select(endswith("${$3:-linux_arm64.tar.gz}"))' \
    | xargs curl -L
}

# ==================== Pre-checks ====================

# Check if the script is run as root
if [ "$EUID" -ne 0 ]; then
  echo "${RED}This script must run with sudo privilges.${NC}"
  exit 1
fi

# Check if the architecture is ARM64, 32-bit would not be supported by the
# selected mediaMTX binary; the Raspberry Pi Zero W (first gen) is 32-bit only
if [ uname -m != "aarch64" ]; then
    echo "Please use a 64-bit ARM system. 32-bit is currently not supported."
    echo "Note: Install manually to make it work on 32-bit systems."
    exit 1
fi

# if XDG_CONFIG_HOME is not set, default to ~/.config
if [ -z "$XDG_CONFIG_HOME" ]; then
    export XDG_CONFIG_HOME="$HOME/.config"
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

echo -ne "[$((++IDX))] Installing git..."
if ! command -v git >/dev/null 2>&1; then
    apt-get -qq install -y git
fi
echo " $(check)"

echo -ne "[$((++IDX))] Installing jq..."
if ! command -v jq &> /dev/null; then
    apt-get -qq install -y jq
fi

# NOTE: yq is jq but for YAML files
echo -ne "[$((++IDX))] Installing yq..."
if ! command -v yq &> /dev/null; then
    curl_pkg "mikefarah" "yq" | tar -xz -C /usr/local/bin/yq
    chmod +x /usr/local/bin/yq    
fi
echo " $(check)"

# ========== Clone Repo ==========

echo -ne "[$((++IDX))] Cloning leckerli GitHub repository..."
if [ -d ~/leckerli ]; then
    cd ~/leckerli
    git pull
elif
    git clone $REPO ~/leckerli || { echo "Failed to clone repository"; exit 1; }
fi
echo " $(check)"

# ========== Add motd ==========

# NOTE: on Debian / Raspbian OS, the motd is controlled by PAM. There is a
# /etc/motd file and a /etc/update-motd.d/ directory with scripts that generate
# the motd dynamically on login. To customize the motd, I truncate /etc/motd
# and add my own script to /etc/update-motd.d/ after removing all existing
# scripts

echo -ne "[$((++IDX))] Installing leckerli MOTD..."
truncate -s 0 /etc/motd
rm -f /run/motd.d/*
cp ops/motd/01-leckerli  /etc/update-motd.d/
echo " $(check)"

# ========== Install mediaMTX ==========

echo -ne "[$((++IDX))] Installing mediamtx..."
if ! command -v mediamtx &> /dev/null; then
    mkdir -p /tmp/mediamtx
    curl_pkg "bluenviron" "mediamtx" | tar -xz -C /tmp/mediamtx
    mv /tmp/mediamtx/mediamtx /usr/local/bin/mediamtx
    chmod +x /usr/local/bin/mediamtx
fi
echo " $(check)"

echo -ne "[$((++IDX))] Configuring mediamtx..."
mkdir -p ${XDG_CONFIG_HOME}/mediamtx
mv /tmp/mediamtx/mediamtx.yml ${XDG_CONFIG_HOME}/mediamtx/mediamtx.yml
rm -rf /tmp/mediamtx
yq -i '
    .rtsp = "no" |
    .rtmp = "no" |
    .hls = "no" |
    .srt = "no" |
    .pathDefaults.rpiCameraTextOverlayEnable = true |
    .pathDefaults.rpiCameraTextOverlay = "%Y-%m-%d %H:%M:%S - Leckerli" |
    .pathDefaults.rpiCameraBitrate = 16000 |
    del(.paths.all_others) |
    .paths.cam.source = "rpiCamera" |
    .paths.cam.sourceOnDemand = true 
' ${XDG_CONFIG_HOME}/mediamtx/mediamtx.yml
echo " $(check)"

echo -ne "[$((++IDX))] Adding mediamtx systemd service unit..."
if [ ! -f /etc/systemd/system/mediamtx.service ]; then
    cp ~/leckerli/ops/mediamtx.service /etc/systemd/system/mediamtx.service
    systemctl enable mediamtx.service
fi
echo " $(check)"

echo -ne "[$((++IDX))] Starting mediamtx..."
if ! systemctl is-active --quiet mediamtx.service; then
    systemctl start mediamtx.service
fi
echo " $(check)"

# ========== Enable PWM ==========

echo -ne "[$((++IDX))] Enabling PWM..."
if ! ls /dev | grep pwm; then
    # edit /boot/firmware/config.txt to enable PWM permanently
    echo "dtoverlay=pwm-2chan" >> /boot/firmware/config.txt
    # for this session, enable temporarily to avoid reboot
    dtoverlay pwm-2chan
fi
echo " $(check)"

# ========== Leckerli Binary ==========

# echo -n "${IDX} Fetching Leckerli binary..."
# curl_pkg "lsg551" "leckerli" | tar -xz -C /usr/local/bin leckerli
# chmod +x /usr/local/bin/leckerli
# check

# echo -n "${IDX} Installing Leckerli systemd service..."
# cp ~/leckerli/ops/leckerli.service /etc/systemd/system/leckerli.service
# systemctl enable leckerli.service
# check

# echo -n "${IDX} Starting Leckerli..."
# systemctl start leckerli.service
# check

# ========== Finalize ==========

echo "\n\n"
echo -e "${GREEN}Installation completed!${NC}"
echo "\n"
echo -e "$Everything should be up and running now. The web interface is available at:"
echo "\n\n"
echo -e "    http://leckerli.local"
echo "\n\n"
echo -e "If you have any issues, please check the docs..."