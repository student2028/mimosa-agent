"""
Agent profile routes — CRUD for agent configurations.
"""

import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from routes.deps import mimosa
from host.app_state import get_mimosa_state

router = APIRouter(prefix="/v1/agent-profiles", tags=["agent-profiles"])


def _state(request: Request | None = None):
    if request is not None:
        return mimosa(request)
    return get_mimosa_state()


@router.get("")
async def list_agent_profiles():
    state = _state()
    profiles = sorted(
        state.load_agent_profiles(),
        key=lambda item: (-item["updated_at"], item["name"].lower()),
    )
    return {"profiles": [state.agent_profile_summary(p) for p in profiles]}


@router.get("/{agent_id}")
async def get_agent_profile(agent_id: str):
    state = _state()
    profile = state.get_agent_profile(agent_id)
    if not profile:
        return JSONResponse({"error": "agent profile not found"}, status_code=404)
    return {"profile": state.agent_profile_summary(profile)}


@router.post("")
async def create_agent_profile(request: Request):
    state = _state(request)
    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    now = time.time()
    profile = state.normalize_agent_profile({
        "agent_id": uuid.uuid4().hex[:16],
        "name": name,
        "model": str(body.get("model") or "").strip(),
        "role_prompt": str(body.get("role_prompt") or "").strip(),
        "avatar": str(body.get("avatar") or "").strip(),
        "tags": body.get("tags") if isinstance(body.get("tags"), list) else [],
        "allowed_tools": body.get("allowed_tools") if isinstance(body.get("allowed_tools"), list) else [],
        "skills": body.get("skills") if isinstance(body.get("skills"), list) else [],
        "tool_set": body.get("tool_set"),
        "metadata": body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
        "created_at": now,
        "updated_at": now,
    })
    assert profile is not None
    profiles = state.load_agent_profiles()
    profiles.append(profile)
    state.save_agent_profiles(profiles)
    return {"ok": True, "profile": state.agent_profile_summary(profile)}


@router.put("/{agent_id}")
async def update_agent_profile(agent_id: str, request: Request):
    state = _state(request)
    body = await request.json()
    profiles = state.load_agent_profiles()
    for idx, current in enumerate(profiles):
        if current["agent_id"] != agent_id:
            continue
        name = str(body.get("name") or current["name"]).strip()
        if not name:
            return JSONResponse({"error": "name required"}, status_code=400)
        updated = state.normalize_agent_profile({
            **current,
            "name": name,
            "model": str(body.get("model") or "").strip(),
            "role_prompt": str(body.get("role_prompt") or "").strip(),
            "avatar": str(body.get("avatar") or current.get("avatar") or "").strip(),
            "tags": body.get("tags") if isinstance(body.get("tags"), list) else current.get("tags", []),
            "allowed_tools": body.get("allowed_tools") if isinstance(body.get("allowed_tools"), list) else current.get("allowed_tools", []),
            "skills": body.get("skills") if isinstance(body.get("skills"), list) else current.get("skills", []),
            "tool_set": body.get("tool_set") if "tool_set" in body else current.get("tool_set", ""),
            "metadata": body.get("metadata") if isinstance(body.get("metadata"), dict) else current.get("metadata", {}),
            "updated_at": time.time(),
        })
        assert updated is not None
        profiles[idx] = updated
        state.save_agent_profiles(profiles)
        return {"ok": True, "profile": state.agent_profile_summary(updated)}
    return JSONResponse({"error": "agent profile not found"}, status_code=404)


@router.delete("/{agent_id}")
async def delete_agent_profile(agent_id: str):
    state = _state()
    profiles = state.load_agent_profiles()
    next_profiles = [p for p in profiles if p["agent_id"] != agent_id]
    if len(next_profiles) == len(profiles):
        return JSONResponse({"error": "agent profile not found"}, status_code=404)
    state.save_agent_profiles(next_profiles)
    return {"ok": True}
