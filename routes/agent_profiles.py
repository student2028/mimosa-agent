"""
Agent profile routes — CRUD for agent configurations.
"""

import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/v1/agent-profiles", tags=["agent-profiles"])


def _helpers():
    """Import profile helpers from server module (avoids circular import at module level)."""
    from server import (
        _load_agent_profiles,
        _save_agent_profiles,
        _get_agent_profile,
        _normalize_agent_profile,
        _agent_profile_summary,
    )
    return (
        _load_agent_profiles,
        _save_agent_profiles,
        _get_agent_profile,
        _normalize_agent_profile,
        _agent_profile_summary,
    )


@router.get("")
async def list_agent_profiles():
    load, _, _, _, summary = _helpers()
    profiles = sorted(
        load(),
        key=lambda item: (-item["updated_at"], item["name"].lower()),
    )
    return {"profiles": [summary(p) for p in profiles]}


@router.get("/{agent_id}")
async def get_agent_profile(agent_id: str):
    _, _, get, _, summary = _helpers()
    profile = get(agent_id)
    if not profile:
        return JSONResponse({"error": "agent profile not found"}, status_code=404)
    return {"profile": summary(profile)}


@router.post("")
async def create_agent_profile(request: Request):
    load, save, _, normalize, summary = _helpers()
    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    now = time.time()
    profile = normalize({
        "agent_id": uuid.uuid4().hex[:16],
        "name": name,
        "model": str(body.get("model") or "").strip(),
        "role_prompt": str(body.get("role_prompt") or "").strip(),
        "avatar": str(body.get("avatar") or "").strip(),
        "tags": body.get("tags") if isinstance(body.get("tags"), list) else [],
        "allowed_tools": body.get("allowed_tools") if isinstance(body.get("allowed_tools"), list) else [],
        "skills": body.get("skills") if isinstance(body.get("skills"), list) else [],
        "metadata": body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
        "created_at": now,
        "updated_at": now,
    })
    assert profile is not None
    profiles = load()
    profiles.append(profile)
    save(profiles)
    return {"ok": True, "profile": summary(profile)}


@router.put("/{agent_id}")
async def update_agent_profile(agent_id: str, request: Request):
    load, save, _, normalize, summary = _helpers()
    body = await request.json()
    profiles = load()
    for idx, current in enumerate(profiles):
        if current["agent_id"] != agent_id:
            continue
        name = str(body.get("name") or current["name"]).strip()
        if not name:
            return JSONResponse({"error": "name required"}, status_code=400)
        updated = normalize({
            **current,
            "name": name,
            "model": str(body.get("model") or "").strip(),
            "role_prompt": str(body.get("role_prompt") or "").strip(),
            "avatar": str(body.get("avatar") or current.get("avatar") or "").strip(),
            "tags": body.get("tags") if isinstance(body.get("tags"), list) else current.get("tags", []),
            "allowed_tools": body.get("allowed_tools") if isinstance(body.get("allowed_tools"), list) else current.get("allowed_tools", []),
            "skills": body.get("skills") if isinstance(body.get("skills"), list) else current.get("skills", []),
            "metadata": body.get("metadata") if isinstance(body.get("metadata"), dict) else current.get("metadata", {}),
            "updated_at": time.time(),
        })
        assert updated is not None
        profiles[idx] = updated
        save(profiles)
        return {"ok": True, "profile": summary(updated)}
    return JSONResponse({"error": "agent profile not found"}, status_code=404)


@router.delete("/{agent_id}")
async def delete_agent_profile(agent_id: str):
    load, save, _, _, _ = _helpers()
    profiles = load()
    next_profiles = [p for p in profiles if p["agent_id"] != agent_id]
    if len(next_profiles) == len(profiles):
        return JSONResponse({"error": "agent profile not found"}, status_code=404)
    save(next_profiles)
    return {"ok": True}
