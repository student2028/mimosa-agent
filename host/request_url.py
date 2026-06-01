"""Public base URL inference for client-facing links in prompts."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from fastapi import Request


def trust_forwarded_origin() -> bool:
    v = (os.environ.get("CORTEX_TRUST_X_FORWARDED_ORIGIN") or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def normalize_public_base_url(raw: str) -> str:
    """Normalize an origin to ``scheme://host[:port]`` or return ``""`` when invalid."""
    text = (raw or "").strip()
    if not text or any(ch in text for ch in ("\r", "\n", "\t", " ", "<", ">", "`", '"', "'")):
        return ""

    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""

    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        return ""
    if parsed.username or parsed.password:
        return ""
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return ""

    hostname = parsed.hostname
    if not hostname:
        return ""

    port = parsed.port
    if ":" in hostname and not hostname.startswith("["):
        host = f"[{hostname}]"
    else:
        host = hostname
    if port is not None:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def infer_public_base_url(request: Request) -> str:
    """HTTP origin the client used to reach this API."""
    if trust_forwarded_origin():
        forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
        forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
        if forwarded_host:
            forwarded = normalize_public_base_url(
                f"{forwarded_proto or request.url.scheme}://{forwarded_host}"
            )
            if forwarded:
                return forwarded

    return normalize_public_base_url(str(request.base_url).rstrip("/"))
