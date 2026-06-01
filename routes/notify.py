"""
Notification routes — send, list channels, history, config.
"""

import asyncio
import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

from host.app_state import get_mimosa_state

router = APIRouter(prefix="/v1/notify", tags=["notify"])


def _get_notification_manager():
    return get_mimosa_state().notification_manager


def _get_config_file():
    import server

    return server.CONFIG_FILE


@router.post("")
async def send_notification(request: Request):
    """Manually send a notification through all configured channels."""
    body = await request.json()
    title = str(body.get("title", "")).strip()
    content = str(body.get("body") or body.get("content", "")).strip()
    priority = str(body.get("priority", "normal")).strip()
    channels = body.get("channels")

    if not title:
        return JSONResponse({"error": "title required"}, status_code=400)

    mgr = _get_notification_manager()
    notif = await asyncio.to_thread(
        mgr.notify,
        title=title,
        body=content,
        source=str(body.get("source", "manual")),
        priority=priority,
        channels=list(channels) if isinstance(channels, list) else None,
    )
    return {"ok": True, "notification": notif.to_dict()}


@router.get("/channels")
async def list_notification_channels():
    """List all registered notification channels."""
    return {"channels": _get_notification_manager().list_channels()}


@router.get("/history")
async def notification_history(limit: int = 20):
    """Get recent notification history."""
    return {"history": _get_notification_manager().get_history(limit=limit)}


@router.post("/config")
async def update_notify_config(request: Request):
    """Update notification channel configuration.

    Body: {
      "webhook_url": "https://example.com/hook",
      "webhook_headers": { "Authorization": "Bearer xxx" }
    }
    """
    from cortex.integrations.notify import WebhookChannel

    body = await request.json()
    webhook_url = str(body.get("webhook_url", "")).strip()
    webhook_headers = body.get("webhook_headers") or {}

    mgr = _get_notification_manager()

    if webhook_url:
        url_lower = webhook_url.lower()
        if not url_lower.startswith(("http://", "https://")) or \
           "localhost" in url_lower or "127.0.0.1" in url_lower or "169.254" in url_lower:
            return JSONResponse({"error": "Unsafe or invalid webhook URL"}, status_code=400)

        mgr.register(WebhookChannel(url=webhook_url, headers=webhook_headers))

        # Persist to config.json
        config_file = _get_config_file()
        try:
            config: dict = {}
            if config_file.exists():
                try:
                    config = json.loads(config_file.read_text("utf-8"))
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
            config.setdefault("notifications", {})
            config["notifications"]["webhook_url"] = webhook_url
            if webhook_headers:
                config["notifications"]["webhook_headers"] = webhook_headers
            config_file.parent.mkdir(parents=True, exist_ok=True)
            config_file.write_text(
                json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as e:
            logger.warning("Failed to persist notify config: %s", e)

    return {"ok": True, "channels": mgr.list_channels()}
