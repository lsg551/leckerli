"""Structured logging configuration.

Records are rendered as colourised key/value text when the log stream is a TTY
and as JSON otherwise, so interactive use stays readable while ``journalctl``
and pipes receive machine-readable output.
"""

from __future__ import annotations

import logging
import sys
from typing import Literal

import structlog
from structlog.types import Processor

LogFormat = Literal["auto", "json", "text"]

DEFAULT_LEVEL = "info"
DEFAULT_FORMAT: LogFormat = "auto"

_LEVELS: dict[str, int] = {
    "critical": logging.CRITICAL,
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "info": logging.INFO,
    "debug": logging.DEBUG,
}


def configure(level: str = DEFAULT_LEVEL, fmt: LogFormat = DEFAULT_FORMAT) -> None:
    """Configure structlog and the stdlib root logger.

    Records go to stderr: as colourised key/value text when it is a TTY and as
    JSON otherwise, unless `fmt` forces one of them.

    Args:
        level: One of "critical", "error", "warning", "info" or "debug".
        fmt: "json" or "text" to force a format; "auto" picks by stderr.

    Raises:
        RuntimeError: If the log level is not one of the accepted names.
    """
    try:
        numeric_level = _LEVELS[level.lower()]
    except KeyError as error:
        raise RuntimeError(f"invalid log level: {level!r}") from error

    use_json = fmt == "json" or (fmt == "auto" and not sys.stderr.isatty())
    renderer: Processor = (
        structlog.processors.JSONRenderer() if use_json else structlog.dev.ConsoleRenderer()
    )

    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(numeric_level)


def set_level(level: str) -> None:
    """Change the level of the log while the program runs; `configure` sets it at the start.

    structlog asks the root logger whether a record passes, so its level is
    all that changes.

    Raises:
        KeyError: If the log level is not one of the accepted names.
    """
    logging.getLogger().setLevel(_LEVELS[level])
