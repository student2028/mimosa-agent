"""Global rules, .env editor, and config.json routes."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request

from routes.deps import mimosa

logger = logging.getLogger(__name__)

router = APIRouter(tags=["config"])


@router.get("/v1/env")
async def get_env(request: Request):
    """Read the .env file content for web UI editing."""
    state = mimosa(request)
    env_path = state.base_dir / ".env"
    if not env_path.exists():
        return {"content": "", "exists": False}
    content = env_path.read_text("utf-8")
    return {"content": content, "exists": True}


@router.post("/v1/env")
async def save_env(request: Request):
    """Write the .env file and hot-reload providers."""
    body = await request.json()
    content = body.get("content", "")

    state = mimosa(request)
    env_path = state.base_dir / ".env"
    env_path.write_text(content, "utf-8")

    return state.reload_providers()


@router.get("/v1/config")
async def get_config(request: Request):
    return mimosa(request).load_global_config()


@router.post("/v1/config")
async def save_config(request: Request):
    body = await request.json()
    mimosa(request).save_global_config(body)
    return {"ok": True}


@router.post("/v1/rules")
async def save_rules(request: Request):
    body = await request.json()
    mimosa(request).save_global_config(body)
    return {"ok": True}
