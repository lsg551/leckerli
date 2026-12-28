set shell := ["bash", "-cu"]

# In CI, where GITHUB_STEP_SUMMARY is set, the markdown coverage report is
# appended to the job summary; locally only the terminal report is produced.
step_summary := env("GITHUB_STEP_SUMMARY", "")
markdown_report := if step_summary != "" { "--cov-report=markdown-append:" + step_summary } else { "" }

# Versions of the libraries of the web interface. To upgrade one, change its
# version here and run `just vendor`.
htmx_version := "2.0.11"
# The checksum makes sure that only the checked file goes into the wheel.
htmx_sha256 := "d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717"
tailwind_version := "4.3.5"

[private]
default: build

# Build the wheel and sdist distributions
[group("build")]
build:
    uv build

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

# Download htmx and build the stylesheet of the web interface. Both results are
# committed, so building and testing need no download.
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

# Build leckerli/www/app.css from the class names in the web interface. The
# Tailwind program needs no Node; it is downloaded once per version into
# .tools/, which git ignores. `just css --watch` rebuilds on every change.
[group("tools")]
css *flags:
    #!/usr/bin/env bash
    set -euo pipefail
    # Tailwind names its programs by system and processor, e.g. macos-arm64.
    os=$(uname -s | tr '[:upper:]' '[:lower:]' | sed 's/^darwin$/macos/')
    arch=$(uname -m | sed -e 's/aarch64/arm64/' -e 's/x86_64/x64/')
    dir=.tools/tailwindcss-{{ tailwind_version }}-$os-$arch
    if [ ! -x "$dir/tailwindcss" ]; then
        mkdir -p "$dir"
        curl -fsSL --max-time 600 -o "$dir/tailwindcss" \
            "https://github.com/tailwindlabs/tailwindcss/releases/download/v{{ tailwind_version }}/tailwindcss-$os-$arch"
        chmod +x "$dir/tailwindcss"
    fi
    "$dir/tailwindcss" --input styles/tailwind.css --output leckerli/www/app.css --minify {{ flags }}

# Run the test suite
[group("test")]
test:
    uv run pytest

# Run the installer in a Debian arm64 container (needs podman or docker)
[group("test")]
test-install:
    tests/install/run.sh

# Run the test suite with a coverage report
[group("test")]
coverage:
    uv run pytest --cov=leckerli --cov-report=term-missing {{ markdown_report }}
