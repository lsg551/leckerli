#!/usr/bin/env bash

set -eu -o pipefail -o errtrace

API="${LECKERLI_API:-https://api.github.com/repos/lsg551/leckerli}"

# ==================== Utilities ====================

IDX=0

trap 'status=$?; echo "Error: a command failed in line $LINENO."; exit "$status"' ERR

# die prints an error message and stops the installation.
function die {
  echo "Error: $*"
  exit 1
}

# step starts a numbered step with a blank line and its label on a line of its
# own, so that the output of the following commands cannot swallow it.
function step {
  if [ "$IDX" -gt 0 ]; then
    echo
  fi
  echo "[$((++IDX))] $*..."
}

# ==================== Pre-checks ====================

if [ "$EUID" -ne 0 ]; then
  die "This script must run with sudo privileges."
fi

# Check if the architecture is ARM64, 32-bit would not be supported; the
# Raspberry Pi Zero W (first gen) is 32-bit only
if [ "$(uname -m)" != "aarch64" ]; then
  die "Please use a 64-bit ARM system. 32-bit is currently not supported. Note: Install manually to make it work on 32-bit systems."
fi

# LECKERLI_VERSION names the release to install, pre-releases included, as the
# tag shows it (`v0.1.0-beta.1`) or as the package version (`0.1.0-beta.1`).
# Without it, the latest stable release is installed.
VERSION="${LECKERLI_VERSION:-}"
if [ -n "$VERSION" ]; then
  VERSION="${VERSION#v}"
  if ! [[ "$VERSION" =~ ^[0-9]+(\.[0-9]+)*(-[0-9A-Za-z.-]+)?$ ]]; then
    die "LECKERLI_VERSION='${LECKERLI_VERSION}' is not a release version, e.g. 0.1.0 or 0.1.0-beta.1."
  fi
fi

# The reply of the API and the wheel are kept in a temporary directory
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# ==================== Refresh the package index ====================

step "Refreshing the package index"
apt-get update

# ==================== Install tools ====================

step "Installing curl and jq"
missing=()
for tool in curl jq; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    missing+=("$tool")
  fi
done
if [ "${#missing[@]}" -gt 0 ]; then
  apt-get -qq install -y "${missing[@]}"
fi

# ==================== Find the release ====================

# The wheel is found under the schema `leckerli-<version>-py3-none-any.whl`
if [ -n "$VERSION" ]; then
  step "Looking up release v${VERSION}"
  RELEASE_PATH="releases/tags/v${VERSION}"
else
  step "Looking up the latest stable release"
  RELEASE_PATH="releases/latest"
fi

status="$(curl -sS --max-time 60 -o "$WORK/release.json" -w '%{http_code}' --header 'Accept: application/vnd.github+json' "$API/$RELEASE_PATH")"
case "$status" in
200) ;;
404)
  if [ -n "$VERSION" ]; then
    die "There is no release v${VERSION}."
  fi
  die "There is no stable release yet. Set LECKERLI_VERSION to install a pre-release."
  ;;
403)
  die "GitHub refused the request. Without a login it allows 60 requests per hour from one network address, so try again later."
  ;;
*)
  die "GitHub answered with HTTP ${status}."
  ;;
esac

TAG="$(jq -r '.tag_name' "$WORK/release.json")"
wheel_count="$(jq '[(.assets[]?) | select(.name | endswith(".whl"))] | length' "$WORK/release.json")"
case "$wheel_count" in
1) read -r WHEEL_NAME WHEEL_URL <<<"$(jq -r '(.assets[]?) | select(.name | endswith(".whl")) | [.name, .browser_download_url] | @tsv' "$WORK/release.json")" ;;
0) die "The release ${TAG} has no wheel file." ;;
*) die "The release ${TAG} has ${wheel_count} wheel files, so I can't tell which one to install." ;;
esac

# ==================== Download Leckerli ====================

step "Downloading ${WHEEL_NAME} from release ${TAG}"
if ! curl -fsSL --max-time 60 -o "$WORK/$WHEEL_NAME" "$WHEEL_URL"; then
  die "Could not download ${WHEEL_URL}."
fi

# ==================== Enable PWM ====================

step "Enabling PWM"
if ! grep -q 'dtoverlay=pwm-2chan' /boot/firmware/config.txt; then
  # Load the overlay at every start of the Pi.
  echo "dtoverlay=pwm-2chan" >>/boot/firmware/config.txt
fi
if [ ! -e /sys/class/pwm/pwmchip0 ]; then
  # Load it now as well, so that no reboot is needed.
  dtoverlay pwm-2chan
fi

# ==================== Install Leckerli ====================

step "Installing python3-picamera2, python3-gpiozero and python3-venv"
apt-get -qq install -y python3-picamera2 python3-gpiozero python3-venv

# installed_version prints the version of the leckerli in /opt/leckerli as the
# package names it (`0.1.0b4`); `leckerli --version` prints `leckerli <version>`.
function installed_version {
  local version
  version="$(/opt/leckerli/bin/leckerli --version)" || return
  echo "${version#leckerli }"
}

# Empty when leckerli is not installed (or cannot start). Its errors are
# dropped only here: after the installation they must show.
OLD="$(installed_version 2>/dev/null || true)"

step "Installing leckerli into /opt/leckerli"
python3 -m venv --system-site-packages /opt/leckerli
/opt/leckerli/bin/pip -q install --upgrade pip
/opt/leckerli/bin/pip -q install "$WORK/$WHEEL_NAME"
NEW="$(installed_version)"

step "Installing and starting the leckerli service"
/opt/leckerli/bin/leckerli service install

# ==================== Finalize ====================

echo
if [ -n "$OLD" ] && [ "$OLD" != "$NEW" ]; then
  # "Updated", not "Upgraded": LECKERLI_VERSION can also name an older release.
  echo "Updated leckerli from ${OLD} to ${NEW}!"
else
  echo "Installation of ${TAG} completed!"
fi
echo
echo "Everything should be up and running now. The web interface is available at:"
echo "    http://leckerli.local"
echo
