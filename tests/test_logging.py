"""Tests for the structured logging setup."""

from __future__ import annotations

import json

import pytest
import structlog

from leckerli import logging as log_config


def test_json_format_writes_structured_records(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log_config.configure(level="info", fmt="json")

    structlog.get_logger("test").info("hello", answer=42)

    record = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert record["event"] == "hello"
    assert record["level"] == "info"
    assert record["answer"] == 42
    assert "timestamp" in record


def test_level_filters_lower_severities(capsys: pytest.CaptureFixture[str]) -> None:
    log_config.configure(level="warning", fmt="json")

    structlog.get_logger("test").info("ignored")
    structlog.get_logger("test").warning("kept")

    stderr = capsys.readouterr().err
    assert "ignored" not in stderr
    assert "kept" in stderr


def test_invalid_level_is_rejected() -> None:
    with pytest.raises(RuntimeError, match="invalid log level"):
        log_config.configure(level="nope")
