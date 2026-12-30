#!/usr/bin/env bash
# Runs inside a fresh Debian arm64 container, as root. It stands in for what
# only a Raspberry Pi has (see `stub_pi`) and checks what the installer did.
#
#   container.sh fake <folder> <wheel> <port>
#       Runs the installer of the working tree against a copy of the GitHub API:
#       Python's built-in web server serves <folder> on <port> (see run.sh).
#   container.sh release <tag> <wheel>
#       Runs the installer attached to the published release <tag> of the real
#       repository. PRERELEASE=true tells it that the release is a pre-release.
#
# <wheel> is the file name of the wheel built from the working tree. In the
# mode `fake` the copy of the API also offers the older release v0.0.0 with the
# wheel leckerli-0.0.0-py3-none-any.whl (see run.sh); the installer is tested
# upgrading from it.

set -euo pipefail

MODE="${1:?usage: container.sh fake <folder> <wheel> <port> | release <tag> <wheel>}"
ARG2="${2:?}"
ARG3="${3:?}"
ARG4="${4:-}"

# The version is the second part of the wheel's file name.
VERSION="${ARG3#leckerli-}"
VERSION="${VERSION%-py3-none-any.whl}"

TEST_DIR="$(cd "$(dirname "$0")" && pwd)"
# Every call of the stand-ins for dtoverlay and systemctl is noted here.
CALLS=/var/log/stub-calls.log
SERVER=""
INSTALLER=""
OUTPUT=""
INSTALLED=1

# fail prints the output of the last installer run and a message, then stops.
function fail {
    if [ -n "$OUTPUT" ]; then
        echo "$OUTPUT"
    fi
    echo "FAIL: $*" >&2
    exit 1
}

# run_installer runs the installer with LECKERLI_VERSION set to $1 (empty
# leaves it unset), keeps its output in OUTPUT and its exit status in
# INSTALLED.
function run_installer {
    : >"$CALLS"
    set +e
    if [ -n "$1" ]; then
        OUTPUT="$(LECKERLI_VERSION="$1" bash "$INSTALLER" 2>&1)"
    else
        OUTPUT="$(env -u LECKERLI_VERSION bash "$INSTALLER" 2>&1)"
    fi
    INSTALLED=$?
    set -e
}

# assert_web_ui checks that the installed package contains the files that the
# pages load besides the HTML. On the development computer they are served from
# the source folder, so a mistake in packing them would only show on the Pi.
function assert_web_ui {
    local file
    for file in /opt/leckerli/lib/python3.*/site-packages/leckerli/www/{app.css,favicon.svg,apple-touch-icon.png,settings.html,recordings.html,activity.html,icons.svg,vendor/htmx.min.js}; do
        [ -f "$file" ] || fail "$file is missing from the installation"
    done
}

# assert_installed checks that leckerli $1 is installed and was set up.
function assert_installed {
    local version="$1"
    local printed
    printed="$("/opt/leckerli/bin/leckerli" --version)"
    [ "$printed" = "leckerli $version" ] || fail "'leckerli --version' printed '$printed', not 'leckerli $version'"
    grep -qx '^ExecStart=/opt/leckerli/bin/leckerli serve --camera --config /etc/leckerli/config.json --data-dir /var/lib/leckerli --recordings-dir /var/lib/leckerli/recordings$' /etc/systemd/system/leckerli.service \
        || fail "the systemd unit is missing or wrong"
    grep -qx '/usr/local/bin/systemctl enable leckerli.service' "$CALLS" || fail "the service was not enabled"
    grep -qx '/usr/local/bin/systemctl restart leckerli.service' "$CALLS" || fail "the service was not started"
    [ -x /etc/update-motd.d/01-leckerli ] || fail "the login banner is missing"
    grep -qx 'dtoverlay=pwm-2chan' /boot/firmware/config.txt || fail "PWM is not enabled in config.txt"
    grep -qx '/usr/local/bin/dtoverlay pwm-2chan' "$CALLS" || fail "the PWM overlay was not loaded"
    # The container has no journalctl or systemd-tmpfiles: the installer must
    # do without them and still make the folder that keeps the journal.
    [ -d /var/log/journal ] || fail "the journal is not kept across reboots"
    assert_web_ui
}

# expect_success runs the installer with LECKERLI_VERSION set to $1 and checks
# that leckerli $2 is installed afterwards.
function expect_success {
    run_installer "$1"
    [ "$INSTALLED" -eq 0 ] || fail "the installer exited with status $INSTALLED"
    assert_installed "$2"
}

# expect_failure runs the installer with LECKERLI_VERSION set to $1 and checks
# that it fails and says $2.
function expect_failure {
    run_installer "$1"
    [ "$INSTALLED" -ne 0 ] || fail "the installer accepted LECKERLI_VERSION='$1'"
    expect_message "$2"
    OUTPUT=""
}

# expect_message checks that the last installer run said $1 somewhere in its output.
function expect_message {
    grep -qF -- "$1" <<<"$OUTPUT" || fail "the installer did not say: $1"
}

# stub_pi stands in for what only a Raspberry Pi has: the PWM overlay, systemd
# and the picamera2 package of Raspberry Pi OS. The stand-ins for the two
# commands note their calls in $CALLS.
function stub_pi {
    mkdir -p /boot/firmware
    touch /boot/firmware/config.txt

    local tool
    for tool in dtoverlay systemctl; do
        printf '#!/bin/sh\necho "$0 $*" >> %s\n' "$CALLS" >"/usr/local/bin/$tool"
        chmod +x "/usr/local/bin/$tool"
    done

    # An empty package with a version higher than any real one.
    mkdir -p /stub/DEBIAN
    cat >/stub/DEBIAN/control <<'EOF'
Package: python3-picamera2
Version: 99:0
Architecture: all
Maintainer: Leckerli CI <nobody@example.com>
Description: Stand-in for the package of Raspberry Pi OS
 The installer test installs this empty package instead.
EOF
    dpkg-deb --build /stub /stub.deb
    dpkg -i /stub.deb
}

# test_fake runs the installer against the copy of the GitHub API.
function test_fake {
    local www="$ARG2"
    local port="${ARG4:?}"

    INSTALLER="$TEST_DIR/../../install.sh"

    # The web server needs Python, which the installer installs later.
    apt-get update -qq
    apt-get install -y -qq python3

    python3 -m http.server "$port" --bind localhost --directory "$www" &
    SERVER=$!
    trap 'kill "$SERVER" 2>/dev/null || true' EXIT
    # Wait until the server listens; the installer asks it after its first steps.
    local i
    for i in $(seq 50); do
        (exec 3<>"/dev/tcp/localhost/$port") 2>/dev/null && break
        sleep 0.1
    done
    export LECKERLI_API="http://localhost:$port/repos/lsg551/leckerli"

    echo "== A fresh installation of v0.0.0"
    expect_success 0.0.0 0.0.0
    expect_message "Installation of v0.0.0 completed!"
    # `leckerli service install` of this working tree must not log.
    if grep -q 'service installed' <<<"$OUTPUT"; then
        fail "the installer printed a log line of 'leckerli service install'"
    fi
    # The installation makes `leckerli` runnable by its name.
    [ "$(readlink /usr/local/bin/leckerli)" = /opt/leckerli/bin/leckerli ] || fail "leckerli is not linked into /usr/local/bin"
    echo "$OUTPUT"

    echo "== The latest stable release, over the existing installation"
    expect_success "" "$VERSION"
    expect_message "Updated leckerli from 0.0.0 to ${VERSION}!"
    echo "$OUTPUT" | tail -6

    echo "== LECKERLI_VERSION=1.2.3-beta.1, the installed version again"
    expect_success 1.2.3-beta.1 "$VERSION"
    expect_message "Installation of v1.2.3-beta.1 completed!"

    # The container has no PWM, so every run loads the overlay again. The line
    # that loads it at every start of the Pi must still be added only once.
    lines="$(grep -c 'dtoverlay=pwm-2chan' /boot/firmware/config.txt || true)"
    [ "$lines" -eq 1 ] || fail "config.txt has $lines lines for PWM after three installations, not 1"

    echo "== A release without a wheel"
    expect_failure v99.0.0 "has no wheel file"

    echo "== A release that does not exist"
    expect_failure 9.9.9 "There is no release v9.9.9"

    echo "== A value that is no release version"
    expect_failure latest "is not a release version"

    echo "== leckerli service uninstall, run by name"
    printed="$(leckerli --version)"
    [ "$printed" = "leckerli $VERSION" ] || fail "'leckerli --version' by name printed '$printed'"
    leckerli service uninstall
    [ ! -e /etc/systemd/system/leckerli.service ] || fail "the unit is still there after the uninstall"
    [ ! -L /usr/local/bin/leckerli ] || fail "the link is still there after the uninstall"
    [ -d /var/log/journal ] || fail "the uninstall removed the journal of the system"

    # The first installer left its old binary at that path. A file there must
    # not fail the installation: it is left alone and reported.
    echo "== A file is in the way on the PATH"
    echo "the old binary" >/usr/local/bin/leckerli
    set +e
    OUTPUT="$(/opt/leckerli/bin/leckerli service install 2>&1)"
    INSTALLED=$?
    set -e
    [ "$INSTALLED" -eq 0 ] || fail "'leckerli service install' exited with status $INSTALLED because of the file on the PATH"
    expect_message "leckerli is not on the PATH"
    expect_message "/usr/local/bin/leckerli is not a link; move it away and run the installer again"
    [ "$(cat /usr/local/bin/leckerli)" = "the old binary" ] || fail "the file on the PATH was changed"
    [ -e /etc/systemd/system/leckerli.service ] || fail "the unit is missing after an installation with a file on the PATH"
    echo "$OUTPUT" | tail -3

    echo "PASS: the installer passed 6 runs against the copy of the GitHub API"
}

# test_release runs the installer that is attached to a published release.
function test_release {
    local tag="$ARG2"

    if ! command -v curl >/dev/null; then
        apt-get update -qq
        apt-get install -y -qq curl
    fi
    INSTALLER=/tmp/install.sh
    curl -fsSL -o "$INSTALLER" "https://github.com/lsg551/leckerli/releases/download/$tag/install.sh"

    # Without a version the installer takes the latest stable release, which a
    # pre-release never is.
    if [ "${PRERELEASE:-false}" = true ]; then
        expect_success "$tag" "$VERSION"
    else
        expect_success "" "$VERSION"
    fi
    echo "$OUTPUT"
    echo "PASS: the installer of $tag installed leckerli $VERSION"
}

stub_pi

case "$MODE" in
    fake) test_fake "$ARG2" "$ARG3" ;;
    release) test_release "$ARG2" "$ARG3" ;;
    *)
        echo "unknown mode: $MODE" >&2
        exit 1
        ;;
esac
