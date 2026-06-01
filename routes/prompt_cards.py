"""Persisted prompt card shortcuts for the WebUI."""

from __future__ import annotations

import json
import logging
import os
import uuid

from fastapi import APIRouter, Request

logger = logging.getLogger(__name__)

from host.app_state import get_mimosa_state

router = APIRouter(prefix="/api", tags=["prompt-cards"])


def _prompt_cards_file() -> str:
    import os

    return os.path.join(str(get_mimosa_state().cortex_dir), "prompt_cards.json")


def load_prompt_cards() -> list:
    try:
        with open(_prompt_cards_file(), "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_prompt_cards(cards: list) -> None:
    with open(_prompt_cards_file(), "w", encoding="utf-8") as f:
        json.dump(cards, f, ensure_ascii=False, indent=2)


@router.get("/prompt-cards")
async def get_prompt_cards():
    return load_prompt_cards()


@router.post("/prompt-cards")
async def save_prompt_card(request: Request):
    body = await request.json()
    cards = load_prompt_cards()
    card = {
        "id": str(uuid.uuid4())[:8],
        "icon": body.get("icon", "📌"),
        "title": body.get("title", ""),
        "prompt": body.get("prompt", ""),
    }
    cards.append(card)
    save_prompt_cards(cards)
    return {"ok": True, "cards": cards}


@router.delete("/prompt-cards")
async def delete_prompt_card(request: Request):
    body = await request.json()
    card_id = body.get("id", "")
    cards = [c for c in load_prompt_cards() if c.get("id") != card_id]
    save_prompt_cards(cards)
    return {"ok": True, "cards": cards}
