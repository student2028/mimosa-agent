"""
Tests for cortex/logging.py — Structured logging configuration.
"""

import logging
import json
import pytest

from cortex.config.log_config import setup_logging, JSONFormatter, PrettyFormatter


class TestJSONFormatter:
    """Tests for JSON log formatter."""

    def test_format_basic(self):
        formatter = JSONFormatter()
        record = logging.LogRecord(
            name="cortex.core.engine",
            level=logging.INFO,
            pathname="engine.py",
            lineno=42,
            msg="Step completed: %s",
            args=("view_file",),
            exc_info=None,
        )
        output = formatter.format(record)
        parsed = json.loads(output)
        assert parsed["level"] == "INFO"
        assert parsed["module"] == "engine"
        assert "Step completed: view_file" in parsed["msg"]

    def test_format_with_exception(self):
        formatter = JSONFormatter()
        try:
            raise ValueError("test error")
        except ValueError:
            import sys
            record = logging.LogRecord(
                name="test",
                level=logging.ERROR,
                pathname="test.py",
                lineno=1,
                msg="Failed",
                args=(),
                exc_info=sys.exc_info(),
            )
        output = formatter.format(record)
        parsed = json.loads(output)
        assert "exception" in parsed
        assert "ValueError" in parsed["exception"]


class TestPrettyFormatter:
    """Tests for human-readable formatter."""

    def test_format_basic(self):
        formatter = PrettyFormatter()
        record = logging.LogRecord(
            name="cortex.tools",
            level=logging.WARNING,
            pathname="tools.py",
            lineno=10,
            msg="Tool timeout",
            args=(),
            exc_info=None,
        )
        output = formatter.format(record)
        assert "WARNING" in output
        assert "Tool timeout" in output
        assert "cortex.tools" in output


class TestSetupLogging:
    """Tests for setup_logging configuration."""

    def test_setup_default(self):
        setup_logging()
        root = logging.getLogger()
        assert len(root.handlers) > 0

    def test_setup_json_mode(self):
        setup_logging(json_mode=True)
        root = logging.getLogger()
        handler = root.handlers[0]
        assert isinstance(handler.formatter, JSONFormatter)

    def test_setup_pretty_mode(self):
        setup_logging(json_mode=False)
        root = logging.getLogger()
        handler = root.handlers[0]
        assert isinstance(handler.formatter, PrettyFormatter)

    def test_setup_level(self):
        setup_logging(level="DEBUG")
        root = logging.getLogger()
        assert root.level == logging.DEBUG
        # Reset
        setup_logging(level="INFO")
