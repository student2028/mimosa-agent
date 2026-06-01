"""Structured JSON logging for production, human-readable for development.

Usage:
    from cortex.config.log_config import setup_logging
    setup_logging(json_mode=True)  # production
    setup_logging(json_mode=False) # development (default)
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from typing import Any


class JSONFormatter(logging.Formatter):
    """Outputs structured JSON log lines for machine parsing.

    Format:
        {"ts": "2026-03-28T17:50:00", "level": "INFO", "module": "engine", "msg": "..."}
    """

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "module": record.module,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # Include exception info if present
        if record.exc_info and record.exc_info[0]:
            entry["exception"] = self.formatException(record.exc_info)
        # Include extra fields
        if hasattr(record, "request_id"):
            entry["request_id"] = record.request_id
        if hasattr(record, "extra") and record.extra:
            entry["extra"] = record.extra
        return json.dumps(entry, ensure_ascii=False)


class PrettyFormatter(logging.Formatter):
    """Human-readable colored formatter for development."""

    COLORS = {
        "DEBUG": "\033[36m",     # cyan
        "INFO": "\033[32m",      # green
        "WARNING": "\033[33m",   # yellow
        "ERROR": "\033[31m",     # red
        "CRITICAL": "\033[35m",  # magenta
    }
    RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLORS.get(record.levelname, "")
        ts = self.formatTime(record, "%H:%M:%S")
        return (
            f"{color}{ts} [{record.levelname:>7s}]{self.RESET} "
            f"{record.name}: {record.getMessage()}"
        )


def setup_logging(
    *,
    json_mode: bool | None = None,
    level: str = "INFO",
) -> None:
    """Configure the root logger.

    Args:
        json_mode: If True, use JSON formatter. If None, auto-detect from
                   MIMOSA_LOG_FORMAT env var or default to pretty.
        level: Log level (default: INFO). Can be overridden by MIMOSA_LOG_LEVEL.
    """
    if json_mode is None:
        json_mode = os.environ.get("MIMOSA_LOG_FORMAT", "").lower() == "json"

    log_level = os.environ.get("MIMOSA_LOG_LEVEL", level).upper()

    handler = logging.StreamHandler(sys.stderr)
    if json_mode:
        handler.setFormatter(JSONFormatter())
    else:
        handler.setFormatter(PrettyFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, log_level, logging.INFO))

    # Quiet down noisy libraries
    for noisy in ("httpx", "httpcore", "uvicorn.access", "watchfiles"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
