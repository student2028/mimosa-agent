"""Shared test helpers for all tests in the tests/ directory."""

from fastapi.testclient import TestClient


class AuthedTestClient(TestClient):
    """TestClient that automatically includes the auth Bearer token."""

    def __init__(self, app, token: str, **kwargs):
        super().__init__(app, **kwargs)
        self._auth_token = token

    def request(self, method, url, **kwargs):
        headers = kwargs.pop("headers", {}) or {}
        if isinstance(headers, dict):
            if "Authorization" not in headers and "authorization" not in headers:
                headers["Authorization"] = f"Bearer {self._auth_token}"
        kwargs["headers"] = headers
        return super().request(method, url, **kwargs)
