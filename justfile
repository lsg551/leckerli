set shell := ["bash", "-cu"]

# In CI, where GITHUB_STEP_SUMMARY is set, the markdown coverage report is
# appended to the job summary; locally only the terminal report is produced.
step_summary := env("GITHUB_STEP_SUMMARY", "")
markdown_report := if step_summary != "" { "--cov-report=markdown-append:" + step_summary } else { "" }

# Versions of the libraries of the web interface. To upgrade one, change its
# version here, enter the checksum of the new download and run `just vendor`.
htmx_version := "2.0.11"
# The checksum makes sure that only the checked file goes into the wheel.
htmx_sha256 := "d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717"
tailwind_version := "4.3.5"
# The checksums make sure that only the checked programs run, one for each
# computer that runs `just css`: the maintainer's and the CI runner's.
tailwind_sha256_macos_arm64 := "f3f4f5d1727e2b693b8f1c9a1492b5dd87008c86ea286bee1589cb458e6235fc"
tailwind_sha256_linux_x64 := "e47695cee3f0d90623a91f3939b08bdee610eb5ad99340adff9d4145b284d6cc"

# Where `just css` writes the stylesheet. `vendor-check` builds elsewhere.
css_output := "leckerli/www/app.css"

[private]
default: build

# Build the wheel and sdist distributions
[group("build")]
build:
    uv build

# The servo is a mock, so that dispensing can be tried without a Pi, and the
# log of the service is a sample, so that the System page has something to
# download.

# Start the server for development on port 8000, restarting it on changes
[group("build")]
dev:
    uv run python tests/dev/activity.py --if-missing
    uvx watchfiles --filter python "uv run leckerli serve --mock-servo --mock-log -a localhost -p 8000" leckerli

# Like `dev`, with a moving test pattern from FFmpeg as the camera, so no Pi
# is needed: the stream can be watched and recorded, through FFmpeg.

# Start the server for development on port 8000 with a test picture as the camera. Needs FFmpeg
[group("build")]
dev-camera:
    uv run python tests/dev/activity.py --if-missing
    uvx watchfiles --filter python \
        "bash -c 'ffmpeg -v error -re -f lavfi -i testsrc=size=640x480:rate=10 -c:v mjpeg -q:v 5 -f mjpeg - | uv run leckerli serve --camera-stdin --mock-servo --mock-log -a localhost -p 8000'" \
        leckerli

# Write sample recordings into the recordings folder, to try the recordings page. Needs FFmpeg
[group("build")]
samples:
    uv run python tests/dev/samples.py

# Run all static checks as CI does
[group("tools")]
check:
    #!/usr/bin/env bash
    set -u
    fail=0
    uv run ruff format --check || fail=1
    uv run ruff check          || fail=1
    uv run ty check            || fail=1
    just --fmt --check         || fail=1
    just vendor-check          || fail=1
    exit $fail

# Auto-format and auto-fix the code and the justfile
[group("tools")]
format:
    uv run ruff format
    uv run ruff check --fix
    just --fmt

# Serve the docs locally and rebuild on change
[group("tools")]
docs addr="localhost:8001":
    uv run zensical serve --dev-addr {{ addr }}

# Both results are committed, so building and testing need no download.

# Download htmx and build the stylesheet of the web interface.
[group("tools")]
vendor: css
    #!/usr/bin/env bash
    set -euo pipefail
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    curl -fsSL --max-time 60 -o "$tmp/htmx.min.js" \
        "https://github.com/bigskysoftware/htmx/releases/download/v{{ htmx_version }}/htmx.min.js"
    if ! echo "{{ htmx_sha256 }}  $tmp/htmx.min.js" | shasum -a 256 --check; then
        echo "Error: htmx {{ htmx_version }} does not match htmx_sha256 in the justfile." >&2
        echo "SHA-256 of the downloaded file: $(shasum -a 256 "$tmp/htmx.min.js" | cut -d ' ' -f 1)" >&2
        exit 1
    fi
    mkdir -p leckerli/www/vendor
    mv "$tmp/htmx.min.js" leckerli/www/vendor/htmx.min.js

# The Tailwind program needs no Node; it is downloaded once per version into
# .tools/, which git ignores, after its checksum is checked. `just css --watch`
# rebuilds on every change.

# Build leckerli/www/app.css from the class names in the web interface.
[group("tools")]
css *flags:
    #!/usr/bin/env bash
    set -euo pipefail
    # Tailwind names its programs by system and processor, e.g. macos-arm64.
    os=$(uname -s | tr '[:upper:]' '[:lower:]' | sed 's/^darwin$/macos/')
    arch=$(uname -m | sed -e 's/aarch64/arm64/' -e 's/x86_64/x64/')
    dir=.tools/tailwindcss-{{ tailwind_version }}-$os-$arch
    if [ ! -x "$dir/tailwindcss" ]; then
        case "$os-$arch" in
            macos-arm64) checksum="{{ tailwind_sha256_macos_arm64 }}" ;;
            linux-x64) checksum="{{ tailwind_sha256_linux_x64 }}" ;;
            *)
                echo "Error: the justfile has no checksum for the Tailwind program of $os-$arch; add it next to tailwind_version." >&2
                exit 1
                ;;
        esac
        tmp=$(mktemp -d)
        trap 'rm -rf "$tmp"' EXIT
        curl -fsSL --max-time 600 -o "$tmp/tailwindcss" \
            "https://github.com/tailwindlabs/tailwindcss/releases/download/v{{ tailwind_version }}/tailwindcss-$os-$arch"
        if ! echo "$checksum  $tmp/tailwindcss" | shasum -a 256 --check; then
            echo "Error: the Tailwind {{ tailwind_version }} program of $os-$arch does not match its checksum in the justfile." >&2
            echo "SHA-256 of the downloaded file: $(shasum -a 256 "$tmp/tailwindcss" | cut -d ' ' -f 1)" >&2
            exit 1
        fi
        mkdir -p "$dir"
        mv "$tmp/tailwindcss" "$dir/tailwindcss"
        chmod +x "$dir/tailwindcss"
    fi
    "$dir/tailwindcss" --input styles/app.src.css --output {{ css_output }} --minify {{ flags }}

# htmx is compared with its checksum, the stylesheet with a fresh build. The
# build goes into a temporary folder, so the committed file is not touched.
# Run `just vendor` when the check fails.

# Check that the committed htmx and stylesheet are current.
[group("tools")]
vendor-check:
    #!/usr/bin/env bash
    set -euo pipefail
    if ! echo "{{ htmx_sha256 }}  leckerli/www/vendor/htmx.min.js" | shasum -a 256 --check; then
        echo 'Error: leckerli/www/vendor/htmx.min.js does not match htmx_sha256. Run `just vendor`.' >&2
        exit 1
    fi
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    just css_output="$tmp/app.css" css
    if ! cmp -s leckerli/www/app.css "$tmp/app.css"; then
        echo 'Error: leckerli/www/app.css is not what `just css` builds. Run `just vendor`.' >&2
        exit 1
    fi

# Run the test suite
[group("test")]
test:
    uv run pytest

# Run the pages in a real browser (downloads Firefox for Playwright the first time)
[group("test")]
test-browser:
    uv run --group browser playwright install firefox
    uv run --group browser pytest tests/test_browser.py

# Run the installer in a Debian arm64 container (needs podman or docker)
[group("test")]
test-install:
    tests/install/run.sh

# Run the test suite with a coverage report
[group("test")]
coverage:
    uv run pytest --cov=leckerli --cov-report=term-missing {{ markdown_report }}
