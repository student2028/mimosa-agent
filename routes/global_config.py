"""Global rules, .env editor, and config.json routes."""

from __future__ import annotations

import logging

from dotenv import load_dotenv
from fastapi import APIRouter, Request

logger = logging.getLogger(__name__)

router = APIRouter(tags=["config"])


@router.get("/v1/env")
async def get_env():
    """Read the .env file content for web UI editing."""
    from server import BASE_DIR

    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return {"content": "", "exists": False}
    content = env_path.read_text("utf-8")
    return {"content": content, "exists": True}


@router.post("/v1/env")
async def save_env(request: Request):
    """Write the .env file and hot-reload providers."""
    import server
    from server import BASE_DIR
    from cortex.extensions.providers import init_providers

    body = await request.json()
    content = body.get("content", "")

    env_path = BASE_DIR / ".env"
    env_path.write_text(content, "utf-8")

    load_dotenv(env_path, override=True)
    (
        server._provider_cfgs,
        server._provider_cfg_map,
        server._active_provider_cfg,
        server.MODEL_OPTIONS,
        server.DEFAULT_API_BASE,
        server.DEFAULT_API_KEY,
    ) = init_providers()

    return {
        "status": "ok",
        "active_provider": server._active_provider_cfg.get("provider", ""),
        "providers": [cfg["provider"] for cfg in server._provider_cfgs],
        "model_count": len(server.MODEL_OPTIONS),
    }


@router.get("/v1/config")
async def get_config():
    from server import _load_global_config

    return _load_global_config()


@router.post("/v1/config")
async def save_config(request: Request):
    from server import _save_global_config

    body = await request.json()
    _save_global_config(body)
    return {"ok": True}


@router.post("/v1/rules")
async def save_rules(request: Request):
    from server import _save_global_config

    body = await request.json()
    _save_global_config(body)
    return {"ok": True}
