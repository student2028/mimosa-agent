"""
Auth routes — token management and verification.
"""

import hmac

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from routes.deps import mimosa

router = APIRouter(prefix="/v1/auth", tags=["auth"])

# Loopback addresses that are allowed to retrieve the raw token.
# "testclient" is the synthetic host used by httpx/FastAPI TestClient.
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def _get_auth_token(request: Request | None = None) -> str:
    if request is not None:
        return mimosa(request).auth_token
    from host.app_state import get_mimosa_state
    return get_mimosa_state().auth_token


def _is_loopback(request: Request) -> bool:
    """Check if the request originates from a loopback address."""
    client = request.client
    if not client:
        return False
    host = client.host or ""
    return host in _LOOPBACK_HOSTS


@router.get("/token")
async def get_auth_token(request: Request):
    """Return the server's auth token.

    This endpoint is restricted to loopback/localhost requests only.
    Remote clients receive 403 Forbidden so the token is never
    disclosed over the network.
    """
    if not _is_loopback(request):
        return JSONResponse(
            {"error": "token retrieval is restricted to localhost"},
            status_code=403,
        )
    return {"token": _get_auth_token()}


@router.post("/verify")
async def verify_auth_token(request: Request):
    """Verify a token without requiring auth middleware (exempt path).

    This endpoint is safe to expose because it never reveals the
    actual token — it only returns a boolean validity result.
    """
    body = await request.json()
    candidate = str(body.get("token", "")).strip()
    try:
        if hmac.compare_digest(candidate, _get_auth_token()):
            return {"valid": True}
    except TypeError:
        pass  # non-ASCII input — always invalid
    return JSONResponse({"valid": False, "error": "Invalid token"}, status_code=401)
