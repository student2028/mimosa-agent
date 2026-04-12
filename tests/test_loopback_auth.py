"""
Tests for routes/auth.py — loopback-only token guard.
"""

import pytest
from unittest.mock import MagicMock


class TestIsLoopback:
    """Verify the loopback host check logic."""

    def test_ipv4_loopback(self):
        from routes.auth import _is_loopback
        request = MagicMock()
        request.client.host = "127.0.0.1"
        assert _is_loopback(request) is True

    def test_ipv6_loopback(self):
        from routes.auth import _is_loopback
        request = MagicMock()
        request.client.host = "::1"
        assert _is_loopback(request) is True

    def test_localhost(self):
        from routes.auth import _is_loopback
        request = MagicMock()
        request.client.host = "localhost"
        assert _is_loopback(request) is True

    def test_testclient(self):
        from routes.auth import _is_loopback
        request = MagicMock()
        request.client.host = "testclient"
        assert _is_loopback(request) is True

    def test_remote_ip_rejected(self):
        from routes.auth import _is_loopback
        request = MagicMock()
        request.client.host = "203.0.113.5"
        assert _is_loopback(request) is False

    def test_no_client(self):
        from routes.auth import _is_loopback
        request = MagicMock()
        request.client = None
        assert _is_loopback(request) is False

    def test_empty_host(self):
        from routes.auth import _is_loopback
        request = MagicMock()
        request.client.host = ""
        assert _is_loopback(request) is False


class TestLoopbackHosts:
    """Verify the loopback hosts constant."""

    def test_contains_required_hosts(self):
        from routes.auth import _LOOPBACK_HOSTS
        assert "127.0.0.1" in _LOOPBACK_HOSTS
        assert "::1" in _LOOPBACK_HOSTS
        assert "localhost" in _LOOPBACK_HOSTS

    def test_public_ips_not_in_loopback(self):
        from routes.auth import _LOOPBACK_HOSTS
        assert "0.0.0.0" not in _LOOPBACK_HOSTS
        assert "192.168.1.1" not in _LOOPBACK_HOSTS
        assert "10.0.0.1" not in _LOOPBACK_HOSTS
