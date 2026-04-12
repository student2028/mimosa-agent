"""
Tests for cortexd.py — Process daemon core logic.

Tests PID management, health check, process lifecycle, and command dispatch.
Does NOT actually start servers — all subprocess calls are mocked.
"""

import os
import signal
import tempfile
import time
import threading
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock, PropertyMock

from cortex import daemon as cortexd


class TestPidManagement:
    """Tests for PID file read/write/cleanup."""

    def test_write_and_read_pid(self, tmp_path):
        pid_file = tmp_path / "test.pid"
        cortexd.write_pid(pid_file, 12345)
        assert cortexd.read_pid(pid_file) == 12345

    def test_read_nonexistent_pid(self, tmp_path):
        pid_file = tmp_path / "nonexistent.pid"
        assert cortexd.read_pid(pid_file) is None

    def test_read_corrupt_pid(self, tmp_path):
        pid_file = tmp_path / "corrupt.pid"
        pid_file.write_text("not_a_number")
        assert cortexd.read_pid(pid_file) is None

    def test_remove_pid(self, tmp_path):
        pid_file = tmp_path / "remove.pid"
        pid_file.write_text("99999")
        cortexd.remove_pid(pid_file)
        assert not pid_file.exists()

    def test_remove_nonexistent_pid(self, tmp_path):
        """Should not raise even if file doesn't exist."""
        pid_file = tmp_path / "nope.pid"
        cortexd.remove_pid(pid_file)  # no exception

    def test_write_pid_creates_parent_dirs(self, tmp_path):
        pid_file = tmp_path / "deep" / "nested" / "dir" / "test.pid"
        cortexd.write_pid(pid_file, 42)
        assert cortexd.read_pid(pid_file) == 42


class TestIsAlive:
    """Tests for process liveness detection."""

    def test_current_process_is_alive(self):
        assert cortexd.is_alive(os.getpid()) is True

    def test_nonexistent_pid_is_not_alive(self):
        # PID 99999999 almost certainly doesn't exist
        assert cortexd.is_alive(99999999) is False

    def test_zero_pid(self):
        # os.kill(0, 0) sends to the process group, might work
        # but we mainly care it doesn't crash
        result = cortexd.is_alive(0)
        assert isinstance(result, bool)


class TestHealthCheck:
    """Tests for /health endpoint checking."""

    @patch("cortex.daemon.urllib.request.urlopen")
    def test_healthy_server(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        assert cortexd.health_check() is True

    @patch("cortex.daemon.urllib.request.urlopen", side_effect=ConnectionError("connection refused"))
    def test_unreachable_server(self, _):
        assert cortexd.health_check() is False

    @patch("cortex.daemon.urllib.request.urlopen")
    def test_unhealthy_status_code(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 500
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        assert cortexd.health_check() is False


class TestBuildServerCmd:
    """Tests for server command construction."""

    @patch("cortex.daemon._find_uv", return_value="/usr/local/bin/uv")
    def test_uses_uv_when_available(self, _):
        cmd = cortexd.build_server_cmd()
        assert cmd[0] == "/usr/local/bin/uv"
        assert "run" in cmd
        assert "server.py" in cmd

    @patch("cortex.daemon._find_uv", return_value=None)
    def test_falls_back_to_python(self, _):
        cmd = cortexd.build_server_cmd()
        assert "python" in cmd[0] or "python3" in cmd[0]
        assert "server.py" in cmd


class TestStopProcess:
    """Tests for graceful shutdown logic."""

    def test_stop_nonexistent_process(self):
        """Stopping a non-existent PID should return True (already dead)."""
        result = cortexd.stop_process(99999999, "fake")
        assert result is True

    @patch("cortex.daemon.is_alive", side_effect=[True, False])
    @patch("cortex.daemon.os.kill")
    def test_stop_with_sigterm_success(self, mock_kill, mock_alive):
        """Process responds to SIGTERM within grace period."""
        result = cortexd.stop_process(12345, "test server")
        assert result is True
        mock_kill.assert_called_with(12345, signal.SIGTERM)


class TestCmdStatus:
    """Tests for status command output."""

    @patch("cortex.daemon.read_pid", return_value=None)
    @patch("cortex.daemon.is_alive", return_value=False)
    def test_status_when_stopped(self, _, __, capsys):
        with pytest.raises(SystemExit) as exc:
            cortexd.cmd_status()
        assert exc.value.code == 1  # exit 1 when not running


class TestCmdStop:
    """Tests for stop command."""

    @patch("cortex.daemon.read_pid", return_value=None)
    @patch("cortex.daemon.is_alive", return_value=False)
    def test_stop_when_not_running(self, _, __, capsys):
        cortexd.cmd_stop()
        captured = capsys.readouterr()
        assert "没有运行" in captured.out


class TestConfiguration:
    """Tests for daemon configuration constants."""

    def test_max_restarts_is_reasonable(self):
        assert 5 <= cortexd.MAX_RESTARTS <= 100

    def test_graceful_timeout_is_positive(self):
        assert cortexd.GRACEFUL_TIMEOUT > 0

    def test_health_interval_gt_timeout(self):
        assert cortexd.HEALTH_INTERVAL > cortexd.HEALTH_TIMEOUT

    def test_backoff_max_gte_base(self):
        assert cortexd.RESTART_BACKOFF_MAX >= cortexd.RESTART_BACKOFF_BASE

    def test_log_rotation_config(self):
        assert cortexd.LOG_MAX_BYTES > 0
        assert cortexd.LOG_BACKUP_COUNT >= 1
