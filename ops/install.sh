#!/usr/bin/env bash

REPO="https://github.com/lsg551/Leckerli"

GREEN="\e[0;32m"
# BOLD="\e[22m"
# UNDERLINE="\e[22m"
RED="\e[0;31m"
NC="\e[0m" # No Color
CHECK_MARK="${GREEN}✔${NC}"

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

IDX=0
function idx() {
    IDX=$((IDX + 1))
    echo -n "[$IDX]"
}

function check() {
    echo -e " $CHECK_MARK"
}

# ========== Switch to user ==========

# ========== Update / Upgrade System ==========

echo -n "${IDX} Updating and upgrading packages..."
apt-get update -y
apt-get upgrade -y
check

# ========== Install jq ==========

if ! command -v jq &> /dev/null; then
    echo -n "${IDX} Installing jq..."
    apt-get install -y jq
    check
fi

# ========== Install yq (jq for yaml) ==========

if ! command -v yq &> /dev/null; then
    echo -n "${IDX} Installing yq..."
    curl_pkg "mikefarah" "yq" | tar -xz -C /usr/local/bin/yq
    chmod +x /usr/local/bin/yq
    check
fi

# ========== Clone Leckerli Repo ==========

echo -n "${IDX} Cloning Leckerli repository..."
git clone $REPO ~/Leckerli || { echo "Failed to clone repository"; exit 1; }
check

# ========== Install mediaMTX ==========

echo -n "${IDX} Installing mediamtx..."
mkdir -p /tmp/mediamtx
curl_pkg "bluenviron" "mediamtx" | tar -xz -C /tmp/mediamtx
mv /tmp/mediamtx/mediamtx /usr/local/bin/mediamtx
chmod +x /usr/local/bin/mediamtx
check

echo "${IDX} Updating mediamtx config..."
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
check

echo -n "${IDX} Installing mediamtx systemd service..."
cp ~/Leckerli/ops/mediamtx.service /etc/systemd/system/mediamtx.service
systemctl enable mediamtx.service
check

echo -n "${IDX} Starting mediamtx..."
systemctl start myapp.service
check

# ========== Enable PWM ==========

# TODO : enable permanently
echo -n "${IDX} Enabling PWM"
# edit /boot/firmware/config.txt
# add: dtoverlay=pwm-2chan
# or for the session:
dtoverlay pwm-2chan
check

# ========== Leckerli Binary ==========

echo -n "${IDX} Fetching Leckerli binary..."
curl_pkg "lsg551" "Leckerli" | tar -xz -C /usr/local/bin leckerli
chmod +x /usr/local/bin/leckerli
check

echo -n "${IDX} Installing Leckerli systemd service..."
cp ~/Leckerli/ops/leckerli.service /etc/systemd/system/leckerli.service
systemctl enable leckerli.service
check

echo -n "${IDX} Starting Leckerli..."
systemctl start leckerli.service
check

# ========== Finalize ==========

GAP="  "

echo "\n\n\n"
echo -e "${GAP}${GREEN}Installation completed!${NC}"
echo "\n"
echo -e "${GAP}Everything should be up and running now. The web interface is available at:"
echo "\n\n"
echo -e "${GAP}${GAP}http://leckerli.local"
echo "\n\n"
echo -e "${GAP}If you have any issues, please check the docs..."