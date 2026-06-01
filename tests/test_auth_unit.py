"""
Unit tests for cortex/auth.py — Token management (no server dependency).
"""

import tempfile
from pathlib import Path

import pytest

from cortex.integrations.auth import load_or_create_auth_token, _AUTH_EXEMPT_PREFIXES, _AUTH_EXEMPT_EXACT


class TestLoadOrCreateAuthToken:
    """Tests for token loading and generation."""

    def test_env_var_takes_priority(self, monkeypatch):
        monkeypatch.setenv("CORTEX_API_KEY", "env-token-123")
        with tempfile.TemporaryDirectory() as d:
            token = load_or_create_auth_token(Path(d))
        assert token == "env-token-123"

    def test_existing_file(self, monkeypatch):
        monkeypatch.delenv("CORTEX_API_KEY", raising=False)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "auth_token").write_text("file-token-456", encoding="utf-8")
            token = load_or_create_auth_token(p)
        assert token == "file-token-456"

    def test_auto_generate(self, monkeypatch):
        monkeypatch.delenv("CORTEX_API_KEY", raising=False)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "subdir"
            token = load_or_create_auth_token(p)
            assert len(token) > 20
            assert (p / "auth_token").exists()

    def test_empty_file_regenerates(self, monkeypatch):
        monkeypatch.delenv("CORTEX_API_KEY", raising=False)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "auth_token").write_text("  ", encoding="utf-8")
            token = load_or_create_auth_token(p)
        assert len(token) > 20

    def test_custom_filename(self, monkeypatch):
        monkeypatch.delenv("CORTEX_API_KEY", raising=False)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "my_token").write_text("custom-tok", encoding="utf-8")
            token = load_or_create_auth_token(p, token_filename="my_token")
        assert token == "custom-tok"


class TestAuthExemptions:
    """Tests for exempt paths configuration."""

    def test_exempt_exact(self):
        assert "/" in _AUTH_EXEMPT_EXACT
        assert "/favicon.ico" in _AUTH_EXEMPT_EXACT

    def test_exempt_prefixes(self):
        assert "/health" in _AUTH_EXEMPT_PREFIXES
        assert "/webui/" in _AUTH_EXEMPT_PREFIXES
        assert "/v1/auth/" in _AUTH_EXEMPT_PREFIXES

    def test_api_not_exempt(self):
        path = "/v1/chat/completions"
        in_exact = path in _AUTH_EXEMPT_EXACT
        in_prefix = any(path.startswith(p) for p in _AUTH_EXEMPT_PREFIXES)
        assert not (in_exact or in_prefix)
