"""Mimosa auth — token management and FastAPI middleware."""

from __future__ import annotations

import hmac
import logging
import os
import secrets
from pathlib import Path
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)


def load_or_create_auth_token(
    cortex_dir: Path,
    token_filename: str = "auth_token",
) -> str:
    """Load existing token or generate a new one.

    Priority: CORTEX_API_KEY env var > file > auto-generate.
    """
    env_key = os.environ.get("CORTEX_API_KEY", "").strip()
    if env_key:
        return env_key
    token_file = cortex_dir / token_filename
    if token_file.exists():
        token = token_file.read_text("utf-8").strip()
        if token:
            return token
    # Generate new token
    token = secrets.token_urlsafe(32)
    cortex_dir.mkdir(parents=True, exist_ok=True)
    token_file.write_text(token, encoding="utf-8")
    token_file.chmod(0o600)
    return token


# Paths that do NOT require Bearer token authentication.
# Security notes for exempt paths:
#   /health       — public health check, no sensitive data
#   /webui/       — static frontend assets
#   /v1/auth/token  — has its own loopback-only guard (403 for remote clients)
#   /v1/auth/verify — only returns bool, never reveals the actual token
_AUTH_EXEMPT_PREFIXES = (
    "/health",
    "/webui/",
    "/v1/auth/",
    "/v1/app/config",
    "/v1/tts",
    "/v1/voices",
    "/v1/fs",  # Allow public fetching of whitelisted media files for remote UI tags
)
_AUTH_EXEMPT_EXACT = {"/", "/favicon.ico"}


class BearerTokenMiddleware(BaseHTTPMiddleware):
    """Enforces Bearer token authentication on every request except exempt paths."""

    def __init__(self, app: Any, *, token: str) -> None:
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        # Check exemptions
        if path in _AUTH_EXEMPT_EXACT:
            return await call_next(request)
        for prefix in _AUTH_EXEMPT_PREFIXES:
            if path.startswith(prefix):
                return await call_next(request)

        # Extract token from Authorization header or query param
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            request_token = auth_header[7:].strip()
        else:
            request_token = ""
        if not request_token:
            request_token = request.query_params.get("token", "").strip()

        try:
            valid = request_token and hmac.compare_digest(request_token, self._token)
        except TypeError:
            valid = False

        if not valid:
            return JSONResponse(
                {"error": "unauthorized", "message": "invalid or missing Bearer token"},
                status_code=401,
            )

        return await call_next(request)
