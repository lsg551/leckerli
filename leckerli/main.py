"""Console entry point."""

from __future__ import annotations

import sys

import structlog

from . import logging as log_config
from .cli import run

log = structlog.get_logger(__name__)


def main() -> None:
    """Run the CLI, turning unhandled errors into a log line and exit code 1."""
    log_config.configure()

    try:
        run()
    except KeyboardInterrupt:
        log.info("interrupted")
        sys.exit(130)
    except Exception as error:
        log.error("unhandled error", error=str(error), exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
