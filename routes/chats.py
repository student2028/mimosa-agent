"""
Chat history REST routes — CRUD for web UI chats stored in SQLite.
"""

import time
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from routes.deps import mimosa

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/chats", tags=["chats"])


def _get_db(request: Request):
    """Return the shared CortexDB from bootstrap MimosaState."""
    return mimosa(request).cortex_db


def _to_camel(chat: dict) -> dict:
    """Convert DB snake_case keys to frontend camelCase."""
    return {
        "id": chat.get("id", ""),
        "title": chat.get("title", "New chat"),
        "cascadeId": chat.get("cascade_id", ""),
        "agentId": chat.get("agent_id", ""),
        "createdAt": chat.get("created_at", 0),
        "updatedAt": chat.get("updated_at", 0),
        **({"messages": chat["messages"]} if "messages" in chat else {}),
    }


@router.get("")
async def list_chats(request: Request):
    """List all chats (metadata only, no messages)."""
    db = _get_db(request)
    chats = db.list_chats()
    return {"chats": [_to_camel(c) for c in chats]}


@router.get("/{chat_id}")
async def get_chat(chat_id: str, request: Request):
    """Get a single chat with messages."""
    db = _get_db(request)
    chat = db.get_chat(chat_id)
    if not chat:
        return JSONResponse({"error": "not found"}, status_code=404)
    return {"chat": _to_camel(chat)}


@router.post("")
async def create_chat(request: Request):
    """Create a new chat."""
    body = await request.json()
    chat_id = body.get("id", "")
    if not chat_id:
        return JSONResponse({"error": "id is required"}, status_code=400)

    now = time.time()
    meta = {
        "title": body.get("title", "New chat"),
        "cascade_id": body.get("cascadeId", ""),
        "agent_id": body.get("agentId", ""),
        "created_at": body.get("createdAt", now),
        "updated_at": body.get("updatedAt", now),
    }
    db = _get_db(request)
    db.upsert_chat(chat_id, meta)
    return {"ok": True, "id": chat_id}


@router.put("/{chat_id}")
async def update_chat(chat_id: str, request: Request):
    """Update chat metadata and/or messages."""
    body = await request.json()
    db = _get_db(request)

    now = time.time()
    meta = {
        "title": body.get("title", "New chat"),
        "cascade_id": body.get("cascadeId", ""),
        "agent_id": body.get("agentId", ""),
        "created_at": body.get("createdAt", now),
        "updated_at": body.get("updatedAt", now),
    }
    db.upsert_chat(chat_id, meta)

    # Update messages if provided
    if "messages" in body:
        messages = body["messages"]
        if isinstance(messages, list):
            db.set_chat_messages(chat_id, messages)

    return {"ok": True}


@router.delete("/{chat_id}")
async def delete_chat(chat_id: str, request: Request):
    """Delete a chat and its messages."""
    db = _get_db(request)
    deleted = db.delete_chat(chat_id)
    if not deleted:
        return JSONResponse({"error": "not found"}, status_code=404)
    return {"ok": True}
