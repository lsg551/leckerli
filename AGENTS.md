# AGENTS.md

A treat dispenser for pets: a Python package (`leckerli/`) that serves an MJPEG
camera stream plus a small web UI and a servo "dispense" endpoint. Deployed to a
Raspberry Pi Zero 2 W (64-bit Raspberry Pi OS, Python 3.13).

`docs/` (mkdocs) documents the product, `docs/development/index.md` explains the
design, and `TODO.md` is the maintainer's backlog of known-unfinished work.

## Commands

- `uv sync` — create/update `.venv`. `uv` is the only toolchain; never call a
  bare `python`, `pip` or `pytest`.
- `make check` — lint + typecheck + test. Run this before handing work back.
- `make lint` | `format` | `typecheck` | `test` | `build` (wheel + sdist).
- `make coverage` — coverage is opt-in; in CI it also appends a Markdown report
  to `$GITHUB_STEP_SUMMARY`.
- One test: `uv run pytest tests/test_stream.py -k camera_stops_after_the_idle_timeout`
- The maintainer commits and tags. Don't run `git commit` or `git tag` unless asked.

Coverage is deliberately *not* in pytest's `addopts`: coverage.py's C tracer can't
import on Python 3.15, so the CI matrix runs plain `pytest` and a separate job
runs `--cov` on 3.13. Don't "fix" this by re-adding `--cov` to `addopts`.

## Enforced tooling (don't fight it)

- ruff `select` includes `ANN` (every function needs full annotations) and `T20`
  (`print()` is banned — use structlog). `tests/**` relaxes `ANN` and `ARG` only.
- ty runs with `all = "error"` and `error-on-warning`, and enforces `@override`
  (stdlib `typing.override`; the floor is 3.12). Decorate only *real* overrides:
  `Handler.do_GET` is one, but `Handler.do_POST` is dispatched by name convention
  and is not inherited from `SimpleHTTPRequestHandler`, so decorating it errors.
- `[tool.ty.analysis]` allows the unresolved `picamera2` import and replaces
  `gpiozero` with `Any` (gpiozero ships no `py.typed`).
- `requires-python = ">=3.12"`, ruff `target-version = "py312"` and ty
  `python-version = "3.12"` are all pinned to the floor; CI lints on 3.12 and
  tests 3.12–3.15. Change them together.

## Architecture

- One entrypoint: `leckerli.main:main` → `cli.run()`, with the subcommands
  `serve` and `service {install,uninstall,status}`.
- `lib/camera.py` — `FrameSource` ABC (`frames()` generator), `StdinMjpegSource`
  (debug path) and `Picamera2Source`. The picamera2 API is modelled by a local
  `Camera` Protocol so sources work with fakes and don't import picamera2 at all.
- `server/stream.py` — `StreamPublisher` fans one source out to N subscribers and
  **only runs the camera while somebody is watching**: the consumer starts with
  the first subscriber and stops `idle_timeout` after the last. It also owns the
  idle timer, source-failure reporting and the first-frame timeout. This is the
  subtlest code in the repo: camera teardown happens while holding the condition
  lock on purpose, so don't "simplify" the locking away.
- `server/api.py` — `Handler` serves `/video` (MJPEG), `/api/dispense` and the
  static UI. `/video` waits for the first frame before committing to `200`, so a
  camera that can't start returns `503` instead of a hung stream.
- `service.py` + `data/leckerli.service` — the systemd unit ships **inside the
  wheel** and `leckerli service install` renders `ExecStart` from the running
  interpreter. Don't reintroduce a unit file at the repo root.
- Logging is structlog only (`logging.py`): key/value text on a TTY, JSON when
  piped. The CLI owns the defaults for `addr`, `port`, `--camera-idle-timeout` and
  the log options, with `LECKERLI_*` env fallbacks where an explicit flag wins.
  `create_server(idle_timeout=...)` has no default; pass it.

## Versioning and releases

- **There is no `version` in `pyproject.toml`, and you must not add one.** It comes
  from git tags via setuptools-scm: `v0.1.0` → `0.1.0`, otherwise a dev version
  like `0.0.1.dev21`. `uv version` doesn't work on this project. `--version` and
  the startup log read it back through `importlib.metadata`.
- `release.yml` runs on `v*` tags and creates a **draft**: build wheel → attest →
  `softprops/action-gh-release` twice (generated notes first, then `append_body`
  for the attestation block, because GitHub only prepends custom notes).
  `draft: true` must stay on **both** invocations — omit it on the second and the
  action publishes the draft.
- The asset is renamed to the stable `leckerli-py3-none-any.whl`; the deferred
  `install.sh` fetches exactly that name from `releases/latest/download/`.
- Actions are pinned to commit SHAs with a trailing `# vX.Y.Z` comment, because
  Dependabot (`.github/dependabot.yml`, `github-actions` only) rewrites both.

## Testing

- Tests must never need hardware. Fakes live in `tests/helpers.py` (`FakeCamera`,
  `FakeSource`, `BrokenSource`, `SilentSource`); `motor` and `subprocess` are
  monkeypatched, and `tests/conftest.py` resets structlog between tests.
- HTTP tests bind an ephemeral port on `localhost` and read a bounded byte count
  from `/video`, so they never block on the endless MJPEG stream.
- `tests/__init__.py` exists so that `from tests.helpers import ...` resolves for
  both pytest and ty — don't delete it as redundant.
- Timing-sensitive assertions poll with `wait_until(...)` instead of fixed sleeps.

## Gotchas

- `uv build` creates a `build/` directory; ruff and ty exclude it explicitly. Keep
  those excludes, and keep `build` listed in the Makefile's `.PHONY`.
- `picamera2` is intentionally not a pip dependency: it comes from apt
  (`python3-picamera2`), because its `python-prctl` dependency needs libcap
  headers. On the Pi it is consumed from a `--system-site-packages` venv.
- `install.sh` and the MOTD are knowingly unfinished (see `TODO.md`). The `motd`
  script sits at the repo root, and the deletion of `.github/workflows/docs.yml`
  was intentional. There is no `make docs` target any more; use `uvx mkdocs serve`.
- The Rust implementation was replaced by this Python package. The uncommitted
  deletions under `software/` and of the root `camera.py` are intentional, and
  `docs/development/Contributing.md` still documents the old `cargo`/`cross`
  workflow — don't take it as current.
