#!/usr/bin/env bash
# Runs the installer in a Debian arm64 container (podman or docker) against a
# copy of the GitHub API. The wheel it installs is built from the working tree.

set -euo pipefail

cd "$(dirname "$0")/../.."

# The installer only runs on 64-bit ARM, and the container gets the processor
# type of this computer (macOS calls it arm64, Linux aarch64).
case "$(uname -m)" in
aarch64 | arm64) ;;
*)
  echo "This test needs an ARM64 computer: the installer refuses other processors." >&2
  exit 1
  ;;
esac

RUNTIME=""
for candidate in podman docker; do
  if command -v "$candidate" >/dev/null 2>&1; then
    RUNTIME="$candidate"
    break
  fi
done
if [ -z "$RUNTIME" ]; then
  echo "This test needs podman or docker." >&2
  exit 1
fi

# Check Podman virtual machine is up
if [ "$RUNTIME" = podman ] && [ "$(podman machine inspect --format '{{.State}}' 2>/dev/null)" = stopped ]; then
  echo "The podman machine is stopped. Start it with: podman machine start" >&2
  exit 1
fi

# The scratch files go into a temporary folder
PORT=8765
# setuptools copies the package into build/lib and leaves files behind that are
# gone from the sources. Start from a clean copy, so the wheel really is built
# from the working tree.
rm -rf build/lib
mkdir -p build
WORK="$(mktemp -d "$PWD/build/install-test.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
uv build --wheel --out-dir "$WORK/dist"
WHEEL="$(basename "$WORK"/dist/*.whl)"

# A second wheel with a lower version stands in for an older release, so that
# the installer can be tested upgrading from it. setuptools-scm takes this
# version from the variable instead of git.
rm -rf build/lib
SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0 uv build --wheel --out-dir "$WORK/dist"
OLD_WHEEL=leckerli-0.0.0-py3-none-any.whl

# The folder stands in for GitHub, and Python's built-in web server serves it
# in the container: the answer of the API for each release, and the wheel at
# the address the answer names. The tags are fixed: a working tree without a
# release tag builds a development version, which is never a release.
shopt -s nullglob
API_PATH=/repos/lsg551/leckerli/releases
DOWNLOAD_PATH=/lsg551/leckerli/releases/download
mkdir -p "$WORK/www$API_PATH/tags"
for tag in v1.2.3 v1.2.3-beta.1 v0.0.0 v99.0.0; do
  dir="$WORK/www$DOWNLOAD_PATH/$tag"
  mkdir -p "$dir"
  # The release v99.0.0 has no wheel, v0.0.0 has the older one.
  case "$tag" in
    v99.0.0) wheel="" ;;
    v0.0.0) wheel="$OLD_WHEEL" ;;
    *) wheel="$WHEEL" ;;
  esac
  if [ -n "$wheel" ]; then
    cp "$WORK/dist/$wheel" "$dir"
  fi
  assets=""
  for file in "$dir"/*; do
    assets+="{\"name\":\"${file##*/}\",\"browser_download_url\":\"http://localhost:$PORT${file#"$WORK/www"}\"},"
  done
  printf '{"tag_name":"%s","assets":[%s]}\n' "$tag" "${assets%,}" >"$WORK/www$API_PATH/tags/$tag"
done
cp "$WORK/www$API_PATH/tags/v1.2.3" "$WORK/www$API_PATH/latest"

"$RUNTIME" run --rm -e DEBIAN_FRONTEND=noninteractive -v "$PWD:/src:ro" \
  debian:trixie bash /src/tests/install/container.sh fake "/src/${WORK#"$PWD"/}/www" "$WHEEL" "$PORT"
