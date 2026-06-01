"""Feishu legacy API stubs."""

from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

from host.app_state import get_mimosa_state

router = APIRouter(prefix="/api", tags=["feishu"])


def load_feishu_chat_records() -> list[dict]:
    feishu_chats_file = get_mimosa_state().feishu_chats_file
    if not feishu_chats_file.exists():
        return []
    try:
        data = json.loads(feishu_chats_file.read_text("utf-8"))
        return data if isinstance(data, list) else []
    except (Exception, BaseException) as e:
        if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
        logger.warning("Failed to read Feishu chat records: %s", e)
        return []


def queue_feishu_notification(title: str, content: str) -> str:
    notif = get_mimosa_state().notification_manager.notify(
        title=title,
        body=content,
        source="feishu_legacy",
        channels=["feishu"],
    )
    return notif.id


@router.get("/feishu-chats")
async def feishu_chats():
    return load_feishu_chat_records()


@router.post("/feishu/notify")
async def feishu_notify(request: Request):
    body = await request.json()
    title = str(body.get("title") or "").strip()
    content = str(body.get("content") or "").strip()
    if not title:
        return JSONResponse({"error": "title required"}, status_code=400)
    if not content:
        return JSONResponse({"error": "content required"}, status_code=400)
    item_id = queue_feishu_notification(title, content)
    return {"ok": True, "queued": True, "id": item_id}
