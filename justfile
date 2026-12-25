set shell := ["bash", "-cu"]

# In CI, where GITHUB_STEP_SUMMARY is set, the markdown coverage report is
# appended to the job summary; locally only the terminal report is produced.
step_summary := env("GITHUB_STEP_SUMMARY", "")
markdown_report := if step_summary != "" { "--cov-report=markdown-append:" + step_summary } else { "" }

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

# Serve the docs locally and rebuild on change (port 8000 is the app's default)
[group("tools")]
docs addr="localhost:8001":
    uv run zensical serve --dev-addr {{ addr }}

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
