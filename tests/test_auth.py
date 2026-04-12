"""
Comprehensive tests for the Bearer Token Authentication system.

Covers:
  - Token generation & persistence (_load_or_create_auth_token)
  - BearerTokenMiddleware (exempt paths, header extraction, query param, timing safety)
  - /v1/auth/token endpoint
  - /v1/auth/verify endpoint
  - CORS headers with Authorization
  - Token file permissions
  - Env var override (CORTEX_API_KEY)
  - Edge cases (empty tokens, malformed headers, case sensitivity)
  - Concurrent auth requests
  - All exempt path prefixes
  - Auth + existing endpoint integration
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from tests.helpers import AuthedTestClient


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Fixtures
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@pytest.fixture
def client():
    """Authenticated test client."""
    import server
    return AuthedTestClient(server.app, server.AUTH_TOKEN)


@pytest.fixture
def raw_client():
    """Raw test client WITHOUT auth — for testing 401 behavior."""
    from fastapi.testclient import TestClient
    import server
    return TestClient(server.app)


@pytest.fixture
def token():
    import server
    return server.AUTH_TOKEN


@pytest.fixture
def tmp_dir():
    d = tempfile.mkdtemp(prefix="cortex_auth_test_")
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 1. Token Generation & Persistence
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestTokenGeneration:
    def test_token_is_nonempty(self, token):
        assert token, "AUTH_TOKEN should not be empty"

    def test_token_length(self, token):
        # secrets.token_urlsafe(32) produces 43 chars
        assert len(token) >= 32, f"Token too short: {len(token)}"

    def test_token_file_exists(self):
        import server
        assert server.AUTH_TOKEN_FILE.exists(), ".cortex/auth_token file should exist"

    def test_token_file_content_matches(self, token):
        import server
        file_content = server.AUTH_TOKEN_FILE.read_text("utf-8").strip()
        # Token might come from env var, in which case file might differ
        # But if no env var, file should match
        if not os.environ.get("CORTEX_API_KEY"):
            assert file_content == token

    def test_token_file_permissions(self):
        import server
        import stat
        mode = server.AUTH_TOKEN_FILE.stat().st_mode
        # Owner read/write only (0o600)
        assert mode & 0o777 == 0o600, f"Token file permissions should be 0600, got {oct(mode & 0o777)}"

    def test_token_is_url_safe(self, token):
        """Token should only contain URL-safe chars (base64url)."""
        import re
        assert re.match(r'^[A-Za-z0-9_-]+$', token), f"Token contains non-URL-safe chars: {token[:20]}"

    def test_load_or_create_reads_existing_file(self, tmp_dir):
        """If auth_token file exists, it should be read."""
        from cortex.auth import load_or_create_auth_token
        token_file = tmp_dir / "auth_token"
        token_file.write_text("my-fixed-token", encoding="utf-8")

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CORTEX_API_KEY", None)
            result = load_or_create_auth_token(tmp_dir)
            assert result == "my-fixed-token"

    def test_env_var_takes_priority(self, tmp_dir):
        """CORTEX_API_KEY should override file-based token."""
        from cortex.auth import load_or_create_auth_token
        token_file = tmp_dir / "auth_token"
        token_file.write_text("file-token", encoding="utf-8")

        with patch.dict(os.environ, {"CORTEX_API_KEY": "env-token"}):
            result = load_or_create_auth_token(tmp_dir)
            assert result == "env-token"

    def test_empty_file_triggers_regeneration(self, tmp_dir):
        """If auth_token file is empty, a new token should be generated."""
        from cortex.auth import load_or_create_auth_token
        token_file = tmp_dir / "auth_token"
        token_file.write_text("", encoding="utf-8")

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CORTEX_API_KEY", None)
            result = load_or_create_auth_token(tmp_dir)
            assert len(result) >= 32
            assert result.strip() != ""

    def test_whitespace_only_env_var_ignored(self, tmp_dir):
        """CORTEX_API_KEY with only whitespace should be ignored."""
        from cortex.auth import load_or_create_auth_token
        token_file = tmp_dir / "auth_token"
        token_file.write_text("file-token", encoding="utf-8")

        with patch.dict(os.environ, {"CORTEX_API_KEY": "   "}):
            result = load_or_create_auth_token(tmp_dir)
            assert result == "file-token"


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 2. Exempt Paths — No Auth Required
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestExemptPaths:
    """These paths should be accessible WITHOUT any token."""

    def test_health_no_auth(self, raw_client):
        r = raw_client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

    def test_root_page_no_auth(self, raw_client):
        r = raw_client.get("/")
        assert r.status_code == 200

    def test_webui_css_no_auth(self, raw_client):
        r = raw_client.get("/webui/style.css")
        assert r.status_code != 401

    def test_webui_js_no_auth(self, raw_client):
        r = raw_client.get("/webui/app.js")
        assert r.status_code != 401

    def test_webui_image_no_auth(self, raw_client):
        r = raw_client.get("/webui/ai-avatar.png")
        assert r.status_code != 401

    def test_auth_token_endpoint_no_auth(self, raw_client):
        r = raw_client.get("/v1/auth/token")
        assert r.status_code == 200

    def test_auth_verify_endpoint_no_auth(self, raw_client):
        r = raw_client.post("/v1/auth/verify", json={"token": "anything"})
        # Should be 401 (wrong token) but not blocked by middleware
        assert r.status_code in (200, 401)

    def test_favicon_no_auth(self, raw_client):
        r = raw_client.get("/favicon.ico")
        # 404 is fine (no favicon file), but not 401
        assert r.status_code != 401


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 3. Protected Paths — Auth Required
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestProtectedPaths:
    """These paths should return 401 without a valid token."""

    @pytest.mark.parametrize("path", [
        "/v1/models",
        "/v1/config",
        "/v1/tools",
        "/v1/skills",
        "/v1/mcp",
        "/v1/mcp/states",
        "/v1/rules",
        "/v1/agent-profiles",
        "/v1/schedules",
        "/v1/arenas",
        "/v1/cascade/list",
        "/v1/notify/history",
        "/v1/webhook/history",
    ])
    def test_get_requires_auth(self, raw_client, path):
        r = raw_client.get(path)
        assert r.status_code == 401, f"{path} should require auth, got {r.status_code}"

    @pytest.mark.parametrize("path", [
        "/v1/webhook",
        "/v1/notify",
        "/v1/notify/config",
        "/v1/chat/completions",
    ])
    def test_post_requires_auth(self, raw_client, path):
        r = raw_client.post(path, json={})
        assert r.status_code == 401, f"POST {path} should require auth, got {r.status_code}"

    def test_protected_with_valid_token(self, client):
        r = client.get("/v1/models")
        assert r.status_code == 200

    def test_protected_with_query_token(self, raw_client, token):
        r = raw_client.get(f"/v1/models?token={token}")
        assert r.status_code == 200


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 4. Bearer Header Parsing
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestBearerHeaderParsing:
    def test_valid_bearer_header(self, raw_client, token):
        r = raw_client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200

    def test_bearer_case_insensitive(self, raw_client, token):
        """'bearer' (lowercase) should also work."""
        r = raw_client.get("/v1/models", headers={"Authorization": f"bearer {token}"})
        assert r.status_code == 200

    def test_BEARER_uppercase(self, raw_client, token):
        r = raw_client.get("/v1/models", headers={"Authorization": f"BEARER {token}"})
        assert r.status_code == 200

    def test_missing_bearer_prefix(self, raw_client, token):
        """Token without 'Bearer ' prefix should NOT work."""
        r = raw_client.get("/v1/models", headers={"Authorization": token})
        assert r.status_code == 401

    def test_empty_authorization_header(self, raw_client):
        r = raw_client.get("/v1/models", headers={"Authorization": ""})
        assert r.status_code == 401

    def test_bearer_only_no_token(self, raw_client):
        r = raw_client.get("/v1/models", headers={"Authorization": "Bearer "})
        assert r.status_code == 401

    def test_bearer_with_extra_spaces(self, raw_client, token):
        """Trailing spaces in token should be stripped."""
        r = raw_client.get("/v1/models", headers={"Authorization": f"Bearer {token}   "})
        assert r.status_code == 200

    def test_wrong_token(self, raw_client):
        r = raw_client.get("/v1/models", headers={"Authorization": "Bearer wrong-token-xxx"})
        assert r.status_code == 401

    def test_basic_auth_not_accepted(self, raw_client, token):
        """Basic auth scheme should not be accepted."""
        import base64
        encoded = base64.b64encode(f"user:{token}".encode()).decode()
        r = raw_client.get("/v1/models", headers={"Authorization": f"Basic {encoded}"})
        assert r.status_code == 401


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 5. Query Parameter Token
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestQueryParamToken:
    def test_valid_query_token(self, raw_client, token):
        r = raw_client.get(f"/v1/models?token={token}")
        assert r.status_code == 200

    def test_wrong_query_token(self, raw_client):
        r = raw_client.get("/v1/models?token=wrong-token")
        assert r.status_code == 401

    def test_empty_query_token(self, raw_client):
        r = raw_client.get("/v1/models?token=")
        assert r.status_code == 401

    def test_query_token_with_other_params(self, raw_client, token):
        """Token param should work alongside other query params."""
        r = raw_client.get(f"/v1/webhook/history?limit=5&token={token}")
        assert r.status_code == 200

    def test_header_takes_priority_over_query(self, raw_client, token):
        """If both header and query are provided, header wins."""
        # Valid header + wrong query
        r = raw_client.get(
            "/v1/models?token=wrong",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200

    def test_wrong_header_falls_back_to_query(self, raw_client, token):
        """If header token is empty, query param should be checked."""
        r = raw_client.get(
            f"/v1/models?token={token}",
            headers={"Authorization": "Bearer "},
        )
        assert r.status_code == 200

    def test_url_encoded_query_token(self, raw_client, token):
        """URL-encoded token should work."""
        import urllib.parse
        encoded = urllib.parse.quote(token, safe="")
        r = raw_client.get(f"/v1/models?token={encoded}")
        assert r.status_code == 200


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 6. /v1/auth/token Endpoint
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestAuthTokenEndpoint:
    def test_returns_token(self, raw_client, token):
        r = raw_client.get("/v1/auth/token")
        assert r.status_code == 200
        data = r.json()
        assert "token" in data
        assert data["token"] == token

    def test_returns_json(self, raw_client):
        r = raw_client.get("/v1/auth/token")
        assert "application/json" in r.headers.get("content-type", "")

    def test_accessible_without_auth(self, raw_client):
        """This endpoint should bypass auth middleware."""
        r = raw_client.get("/v1/auth/token")
        assert r.status_code == 200

    def test_token_is_consistent(self, raw_client):
        """Multiple calls should return the same token."""
        r1 = raw_client.get("/v1/auth/token").json()["token"]
        r2 = raw_client.get("/v1/auth/token").json()["token"]
        assert r1 == r2


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 7. /v1/auth/verify Endpoint
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestAuthVerifyEndpoint:
    def test_correct_token(self, raw_client, token):
        r = raw_client.post("/v1/auth/verify", json={"token": token})
        assert r.status_code == 200
        assert r.json()["valid"] is True

    def test_wrong_token(self, raw_client):
        r = raw_client.post("/v1/auth/verify", json={"token": "wrong"})
        assert r.status_code == 401
        assert r.json()["valid"] is False

    def test_empty_token(self, raw_client):
        r = raw_client.post("/v1/auth/verify", json={"token": ""})
        assert r.status_code == 401

    def test_missing_token_field(self, raw_client):
        r = raw_client.post("/v1/auth/verify", json={})
        assert r.status_code == 401

    def test_null_token(self, raw_client):
        r = raw_client.post("/v1/auth/verify", json={"token": None})
        assert r.status_code == 401

    def test_numeric_token(self, raw_client):
        r = raw_client.post("/v1/auth/verify", json={"token": 12345})
        assert r.status_code == 401

    def test_token_with_whitespace(self, raw_client, token):
        """Token with surrounding whitespace should be stripped and matched."""
        r = raw_client.post("/v1/auth/verify", json={"token": f"  {token}  "})
        assert r.status_code == 200
        assert r.json()["valid"] is True

    def test_unicode_token(self, raw_client):
        r = raw_client.post("/v1/auth/verify", json={"token": "中文token🔑"})
        assert r.status_code == 401

    def test_very_long_token(self, raw_client):
        r = raw_client.post("/v1/auth/verify", json={"token": "A" * 10000})
        assert r.status_code == 401

    def test_accessible_without_auth(self, raw_client):
        """Verify endpoint should bypass middleware."""
        r = raw_client.post("/v1/auth/verify", json={"token": "anything"})
        assert r.status_code in (200, 401)  # Not blocked by middleware


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 8. Auth + CORS Interaction
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestAuthCORS:
    def test_cors_preflight_no_auth(self, raw_client):
        """OPTIONS preflight requests should not require auth."""
        r = raw_client.options(
            "/v1/models",
            headers={
                "Origin": "https://example.com",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Authorization",
            },
        )
        assert r.status_code == 200

    def test_cors_allows_authorization_header(self, raw_client, token):
        r = raw_client.get(
            "/v1/models",
            headers={
                "Authorization": f"Bearer {token}",
                "Origin": "https://example.com",
            },
        )
        assert r.status_code == 200


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 9. Error Response Format
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestAuthErrorResponse:
    def test_401_returns_json(self, raw_client):
        r = raw_client.get("/v1/models")
        assert r.status_code == 401
        data = r.json()
        assert "error" in data

    def test_401_error_message(self, raw_client):
        r = raw_client.get("/v1/models")
        data = r.json()
        assert "unauthorized" in data["error"].lower() or "token" in data.get("message", "").lower()

    def test_401_content_type(self, raw_client):
        r = raw_client.get("/v1/models")
        assert "application/json" in r.headers.get("content-type", "")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 10. Auth + Existing Endpoints Integration
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestAuthEndpointIntegration:
    def test_models_with_auth(self, client):
        r = client.get("/v1/models")
        assert r.status_code == 200
        data = r.json()
        # Response can be a list or {"data": [...]} depending on version
        if isinstance(data, dict):
            assert "data" in data
            assert isinstance(data["data"], list)
        else:
            assert isinstance(data, list)

    def test_config_with_auth(self, client):
        r = client.get("/v1/config")
        assert r.status_code == 200

    def test_tools_with_auth(self, client):
        r = client.get("/v1/tools")
        assert r.status_code == 200

    def test_skills_with_auth(self, client):
        r = client.get("/v1/skills")
        assert r.status_code == 200

    def test_agent_profiles_with_auth(self, client):
        r = client.get("/v1/agent-profiles")
        assert r.status_code == 200

    def test_schedules_with_auth(self, client):
        r = client.get("/v1/schedules")
        # 200 if scheduler running, 503 if not — both are valid auth-wise
        assert r.status_code in (200, 503)

    def test_arenas_with_auth(self, client):
        r = client.get("/v1/arenas")
        assert r.status_code == 200

    def test_cascade_list_with_auth(self, client):
        r = client.get("/v1/cascade/list")
        assert r.status_code == 200

    def test_webhook_trigger_with_auth(self, client):
        r = client.post("/v1/webhook", json={"event_type": "auth_test"})
        assert r.status_code == 200

    def test_notify_with_auth(self, client):
        r = client.post("/v1/notify", json={"title": "test", "body": "auth"})
        assert r.status_code == 200

    def test_webhook_history_with_auth(self, client):
        r = client.get("/v1/webhook/history")
        assert r.status_code == 200

    def test_notify_config_with_auth(self, client):
        r = client.post("/v1/notify/config", json={
            "webhook_url": "https://hooks.example.com/test",
        })
        assert r.status_code == 200


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 11. Concurrent Auth Requests
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestConcurrentAuth:
    def test_concurrent_valid_requests(self, token):
        """50 threads hitting authed endpoints simultaneously."""
        from fastapi.testclient import TestClient
        import server
        client = TestClient(server.app)
        errors = []
        results = []

        def make_request(i):
            try:
                r = client.get(
                    "/v1/models",
                    headers={"Authorization": f"Bearer {token}"},
                )
                results.append(r.status_code)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=make_request, args=(i,)) for i in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert all(s == 200 for s in results), f"Some requests failed: {set(results)}"

    def test_concurrent_mixed_auth(self, token):
        """Mix of valid and invalid tokens — should not crash or leak."""
        from fastapi.testclient import TestClient
        import server
        client = TestClient(server.app)
        results = {"ok": 0, "denied": 0, "error": 0}

        def make_request(use_valid):
            try:
                tok = token if use_valid else "invalid-token"
                r = client.get(
                    "/v1/models",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                if r.status_code == 200:
                    results["ok"] += 1
                elif r.status_code == 401:
                    results["denied"] += 1
                else:
                    results["error"] += 1
            except Exception:
                results["error"] += 1

        threads = []
        for i in range(40):
            threads.append(threading.Thread(target=make_request, args=(i % 2 == 0,)))
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert results["error"] == 0
        assert results["ok"] == 20   # even indices use valid token
        assert results["denied"] == 20  # odd indices use invalid token


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 12. Security Edge Cases
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestSecurityEdgeCases:
    def test_token_substring_rejected(self, raw_client, token):
        """A substring of the valid token should not work."""
        r = raw_client.get(
            "/v1/models",
            headers={"Authorization": f"Bearer {token[:10]}"},
        )
        assert r.status_code == 401

    def test_token_with_prefix_rejected(self, raw_client, token):
        """Token with extra prefix should not match."""
        r = raw_client.get(
            "/v1/models",
            headers={"Authorization": f"Bearer x{token}"},
        )
        assert r.status_code == 401

    def test_token_with_suffix_rejected(self, raw_client, token):
        """Token with extra suffix should not match."""
        r = raw_client.get(
            "/v1/models",
            headers={"Authorization": f"Bearer {token}x"},
        )
        assert r.status_code == 401

    def test_double_bearer_rejected(self, raw_client, token):
        r = raw_client.get(
            "/v1/models",
            headers={"Authorization": f"Bearer Bearer {token}"},
        )
        assert r.status_code == 401

    def test_path_traversal_in_exempt_prefix(self, raw_client):
        """Someone trying /v1/auth/../../v1/models should not bypass auth."""
        r = raw_client.get("/v1/auth/../../v1/models")
        # Should either 404 or be treated as a different path
        assert r.status_code != 200 or "models" not in r.text

    def test_null_bytes_in_token(self, raw_client):
        r = raw_client.get(
            "/v1/models",
            headers={"Authorization": "Bearer \x00malicious"},
        )
        assert r.status_code == 401

    def test_newline_in_token(self, raw_client):
        r = raw_client.get(
            "/v1/models",
            headers={"Authorization": "Bearer token\r\nX-Injected: evil"},
        )
        assert r.status_code == 401

    def test_hmac_timing_safety(self, token):
        """Verify that hmac.compare_digest is used (constant time)."""
        from cortex.auth import BearerTokenMiddleware
        import inspect
        src = inspect.getsource(BearerTokenMiddleware.dispatch)
        assert "hmac.compare_digest" in src, "Must use hmac.compare_digest"

    def test_verify_endpoint_uses_hmac(self):
        """Verify endpoint should also use timing-safe comparison."""
        import routes.auth as auth_mod
        import inspect
        src = inspect.getsource(auth_mod.verify_auth_token)
        assert "hmac.compare_digest" in src


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 13. HTTP Method Coverage
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestHTTPMethodAuth:
    """All HTTP methods on protected routes should require auth."""

    def test_get_requires_auth(self, raw_client):
        assert raw_client.get("/v1/models").status_code == 401

    def test_post_requires_auth(self, raw_client):
        assert raw_client.post("/v1/webhook", json={}).status_code == 401

    def test_put_requires_auth(self, raw_client):
        r = raw_client.put("/v1/models", json={})
        # 401 or 405 (method not allowed) — but not 200
        assert r.status_code in (401, 405)

    def test_delete_requires_auth(self, raw_client):
        r = raw_client.delete("/v1/skills/nonexistent")
        assert r.status_code in (401, 404)

    def test_patch_requires_auth(self, raw_client):
        r = raw_client.patch("/v1/models", json={})
        assert r.status_code in (401, 405)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 14. Auth with POST Bodies
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestAuthWithBodies:
    """Auth should work transparently with various POST body types."""

    def test_json_body_with_auth(self, client):
        r = client.post("/v1/notify", json={"title": "t", "body": "b"})
        assert r.status_code == 200

    def test_large_json_body_with_auth(self, client):
        r = client.post("/v1/webhook", json={
            "event_type": "large",
            "payload": {"data": "x" * 4000},
        })
        assert r.status_code == 200

    def test_empty_json_body_no_auth(self, raw_client):
        """Auth rejection should happen before body parsing."""
        r = raw_client.post("/v1/webhook", json={})
        assert r.status_code == 401


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 15. Verify + Token Roundtrip
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestTokenRoundtrip:
    """Simulate what the WebUI does: fetch token, verify it, use it."""

    def test_full_login_flow(self, raw_client):
        """Simulate: fetch token → verify → use for API call."""
        # Step 1: Get token
        r1 = raw_client.get("/v1/auth/token")
        assert r1.status_code == 200
        token = r1.json()["token"]

        # Step 2: Verify token
        r2 = raw_client.post("/v1/auth/verify", json={"token": token})
        assert r2.status_code == 200
        assert r2.json()["valid"] is True

        # Step 3: Use token for API call
        r3 = raw_client.get(
            "/v1/models",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r3.status_code == 200

    def test_invalid_token_flow(self, raw_client):
        """Simulate: user enters wrong token → verify fails → API fails."""
        # Step 1: Verify wrong token
        r1 = raw_client.post("/v1/auth/verify", json={"token": "wrong-token"})
        assert r1.status_code == 401

        # Step 2: Try API with wrong token
        r2 = raw_client.get(
            "/v1/models",
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert r2.status_code == 401


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /v1/proxy-image (SSRF guard + auth)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


class TestProxyImage:
    def test_requires_auth(self, raw_client):
        r = raw_client.get(
            "/v1/proxy-image",
            params={"url": "https://gimg2.baidu.com/image/test.jpg"},
        )
        assert r.status_code == 401

    def test_rejects_disallowed_host(self, client):
        r = client.get(
            "/v1/proxy-image",
            params={"url": "https://evil.example.com/a.jpg"},
        )
        assert r.status_code == 403
        assert "host" in r.json().get("error", "").lower()

    def test_rejects_bad_scheme(self, client):
        r = client.get(
            "/v1/proxy-image",
            params={"url": "ftp://gimg2.baidu.com/a.jpg"},
        )
        assert r.status_code == 400
