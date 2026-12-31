"""Shared fixtures."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
import structlog

from tests.helpers import stop_servers


@pytest.fixture(autouse=True)
def _reset_logging() -> Iterator[None]:
    """Keep logging configuration from leaking between tests."""
    yield
    structlog.reset_defaults()
    logging.getLogger().handlers.clear()
    # A test may have raised the level; Python starts with warnings only.
    logging.getLogger().setLevel(logging.WARNING)


@pytest.fixture(autouse=True)
def _stop_servers() -> Iterator[None]:
    """Stop the servers a test started."""
    yield
    stop_servers()
