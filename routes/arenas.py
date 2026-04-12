"""
Arena (multi-agent) routes — full CRUD, messaging, orchestration, memory, events.
"""

import asyncio
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/arenas", tags=["arenas"])


def _get_arena_deps():
    from server import (
        ARENAS_DIR,
        _get_agent_profile,
        _run_arena_turns,
        _parse_orchestration_policy,
        _parse_room_mode,
        _parse_participant_kind,
        _validate_arena_participants,
        _apply_arena_participants,
        _coerce_message_text,
        _format_room_sse_event,
        _sse_event,
    )
    from cortex.arena import (
        get_arena_manager,
        ParticipantKind,
        DiscussionStatus,
        ArtifactKind,
    )
    return {
        "ARENAS_DIR": ARENAS_DIR,
        "_get_agent_profile": _get_agent_profile,
        "_run_arena_turns": _run_arena_turns,
        "_parse_orchestration_policy": _parse_orchestration_policy,
        "_parse_room_mode": _parse_room_mode,
        "_parse_participant_kind": _parse_participant_kind,
        "_validate_arena_participants": _validate_arena_participants,
        "_apply_arena_participants": _apply_arena_participants,
        "_coerce_message_text": _coerce_message_text,
        "_format_room_sse_event": _format_room_sse_event,
        "_sse_event": _sse_event,
        "get_arena_manager": get_arena_manager,
        "ParticipantKind": ParticipantKind,
        "DiscussionStatus": DiscussionStatus,
        "ArtifactKind": ArtifactKind,
    }


@router.get("")
async def arena_list():
    d = _get_arena_deps()
    return {"arenas": d["get_arena_manager"](storage_dir=d["ARENAS_DIR"]).list_arenas()}


@router.post("")
async def create_arena(request: Request):
    d = _get_arena_deps()
    body = await request.json()
    title = str(body.get("title") or "").strip()
    goal = str(body.get("goal") or body.get("task_goal") or "").strip()
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}

    try:
        policy = d["_parse_orchestration_policy"](str(body.get("orchestration_policy") or "handoff"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    try:
        mode = d["_parse_room_mode"](str(body.get("mode") or "discuss"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)

    parsed_work_items: list[dict] = []
    initial_work_items = body.get("work_items")
    if isinstance(initial_work_items, list):
        for item in initial_work_items:
            if not isinstance(item, dict):
                continue
            item_title = str(item.get("title") or "").strip()
            if not item_title:
                continue
            assigned_profile_id = str(item.get("assigned_agent_profile_id") or "").strip()
            if assigned_profile_id and not d["_get_agent_profile"](assigned_profile_id):
                return JSONResponse(
                    {"error": f"agent profile not found: {assigned_profile_id}"},
                    status_code=400,
                )
            parsed_work_items.append({
                "title": item_title,
                "description": str(item.get("description") or ""),
                "assigned_agent_profile_id": assigned_profile_id,
                "depends_on": item.get("depends_on") if isinstance(item.get("depends_on"), list) else [],
                "metadata": item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
            })

    if body.get("create_room") and body.get("participants"):
        try:
            d["_validate_arena_participants"](body.get("participants"))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    arena = d["get_arena_manager"]().create_arena(
        title=title,
        mode=mode,
        orchestration_policy=policy,
        metadata=metadata,
        task_goal=goal,
    )

    for wi in parsed_work_items:
        arena.add_work_item(**wi)

    try:
        d["_apply_arena_participants"](arena, body.get("participants"))
    except ValueError as e:
        d["get_arena_manager"]().delete_arena(arena.arena_id)
        return JSONResponse({"error": str(e)}, status_code=400)

    return arena.to_dict()


@router.get("/{arena_id}")
async def get_arena(arena_id: str):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)
    return arena.to_dict()


@router.delete("/{arena_id}")
async def delete_arena(arena_id: str):
    """Delete an arena (group chat) by ID."""
    d = _get_arena_deps()
    deleted = d["get_arena_manager"]().delete_arena(arena_id)
    if not deleted:
        return JSONResponse({"error": "arena not found"}, status_code=404)
    return {"ok": True}


@router.post("/{arena_id}/participants")
async def add_room_participant(arena_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)

    try:
        kind = d["_parse_participant_kind"](str(body.get("kind") or "agent"))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)

    participant = arena.add_participant(
        name=name,
        kind=kind,
        role_prompt=str(body.get("role_prompt") or ""),
        model=str(body.get("model") or ""),
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
    )
    return {"participant": participant.to_dict(), "arena": arena.to_summary()}


@router.post("/{arena_id}/participants/{participant_id}/recover")
async def recover_room_participant(arena_id: str, participant_id: str):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)
    participant = arena.get_participant(participant_id)
    if not participant:
        return JSONResponse({"error": "participant not found"}, status_code=404)

    arena.mark_participant_recovered(participant, reason="manual_recover_api")
    return {"participant": participant.to_dict(), "arena": arena.to_summary()}


@router.post("/{arena_id}/messages")
async def create_room_message(arena_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    participant_id = str(body.get("participant_id") or "").strip()
    content = d["_coerce_message_text"](body.get("content", ""))
    if not participant_id:
        return JSONResponse({"error": "participant_id required"}, status_code=400)
    if not content:
        return JSONResponse({"error": "content required"}, status_code=400)

    participant = arena.get_participant(participant_id)
    if not participant:
        return JSONResponse({"error": "participant not found"}, status_code=404)

    ParticipantKind = d["ParticipantKind"]
    DiscussionStatus = d["DiscussionStatus"]

    if (
        participant.kind != ParticipantKind.AGENT
        and arena.discussion_status == DiscussionStatus.CONCLUDED
    ):
        arena.discussion_status = DiscussionStatus.ACTIVE
        arena.termination_reason = ""
        arena.append_event(
            "discussion.reopened",
            {
                "reason": "user_reply",
                "participant_id": participant.participant_id,
                "participant_name": participant.name,
            },
        )

    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    message = arena.append_message(
        participant,
        content,
        kind=str(body.get("kind") or "message"),
        metadata=metadata,
    )

    auto_orchestrate = body.get("auto_orchestrate")
    if auto_orchestrate is None:
        auto_orchestrate = participant.kind != ParticipantKind.AGENT
    turns = max(1, min(int(body.get("turns", 1) or 1), 1024))
    generated_messages: list[dict] = []
    if auto_orchestrate:
        generated_messages = await d["_run_arena_turns"](arena, turns=turns)

    return {
        "arena": arena.to_summary(),
        "message": message.to_dict(),
        "generated_messages": generated_messages,
    }


@router.post("/{arena_id}/orchestrate")
async def orchestrate_room(arena_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    raw_ids = body.get("participant_ids")
    participant_ids = [
        str(item).strip()
        for item in raw_ids
        if str(item).strip()
    ] if isinstance(raw_ids, list) else None
    turns = max(1, min(int(body.get("turns", 1) or 1), 1024))
    generated_messages = await d["_run_arena_turns"](
        arena,
        turns=turns,
        participant_ids=participant_ids,
    )
    return {"arena": arena.to_summary(), "generated_messages": generated_messages}


@router.post("/{arena_id}/task-state")
async def update_room_task_state(arena_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    if "goal" in body:
        arena.task_state.goal = str(body["goal"]).strip()
    if "progress" in body and isinstance(body["progress"], list):
        arena.task_state.progress = [str(p).strip() for p in body["progress"] if str(p).strip()]
    if "consensus" in body and isinstance(body["consensus"], list):
        arena.task_state.consensus = [str(c).strip() for c in body["consensus"] if str(c).strip()]
    if "open_questions" in body and isinstance(body["open_questions"], list):
        arena.task_state.open_questions = [str(q).strip() for q in body["open_questions"] if str(q).strip()]

    arena.append_event("task_state.updated", {"task_state": arena.task_state.to_dict()})
    return {"task_state": arena.task_state.to_dict()}


@router.post("/{arena_id}/metadata")
async def update_room_metadata(arena_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    next_metadata = dict(arena.metadata)
    for key, value in metadata.items():
        if key == "default_turns":
            try:
                next_metadata[key] = max(1, min(int(value), 1024))
            except (TypeError, ValueError):
                continue
        else:
            next_metadata[key] = value

    arena.metadata = next_metadata
    arena.touch()
    arena.append_event("arena.metadata.updated", {"metadata": dict(arena.metadata)})
    return {"metadata": dict(arena.metadata)}


@router.get("/{arena_id}/discussion")
async def get_room_discussion(arena_id: str):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)
    return {
        "discussion_state": arena.discussion_state(),
        "signals": [signal.to_dict() for signal in arena.discussion_signals],
    }


@router.post("/{arena_id}/conclude")
async def conclude_room(arena_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)
    body = await request.json()
    reason = str(body.get("reason") or "user_concluded").strip()
    resolution = str(body.get("resolution") or "").strip()
    arena.conclude_discussion(reason=reason, resolution=resolution)
    return {"discussion_state": arena.discussion_state()}


@router.post("/{arena_id}/shared-memory")
async def add_room_shared_memory(arena_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    note = str(body.get("note") or "").strip()
    if not note:
        return JSONResponse({"error": "note required"}, status_code=400)
    tags = [str(tag).strip() for tag in body.get("tags", []) if str(tag).strip()] if isinstance(body.get("tags"), list) else []
    source_refs = [
        str(ref).strip() for ref in body.get("source_refs", [])
        if str(ref).strip()
    ] if isinstance(body.get("source_refs"), list) else []
    entry = arena.add_shared_memory(
        note,
        tags=tags,
        source_refs=source_refs,
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
    )
    return {
        "entry": entry.to_dict(),
        "shared_memory": arena.shared_memory.to_dict(),
    }


@router.post("/{arena_id}/participants/{participant_id}/memory")
async def add_participant_memory(arena_id: str, participant_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)
    participant = arena.get_participant(participant_id)
    if not participant:
        return JSONResponse({"error": "participant not found"}, status_code=404)

    body = await request.json()
    note = str(body.get("note") or "").strip()
    if not note:
        return JSONResponse({"error": "note required"}, status_code=400)
    tags = [str(tag).strip() for tag in body.get("tags", []) if str(tag).strip()] if isinstance(body.get("tags"), list) else []
    source_refs = [
        str(ref).strip() for ref in body.get("source_refs", [])
        if str(ref).strip()
    ] if isinstance(body.get("source_refs"), list) else []
    entry = participant.memory.add(
        note,
        tags=tags,
        source_refs=source_refs,
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
    )
    arena.append_event(
        "participant.memory.added",
        {"participant_id": participant_id, "entry": entry.to_dict()},
    )
    return {"entry": entry.to_dict(), "memory": participant.memory.store.to_dict()}


@router.post("/{arena_id}/memory/lookup")
async def lookup_room_memory(arena_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    ref_ids = [
        str(ref).strip() for ref in body.get("ref_ids", [])
        if str(ref).strip()
    ] if isinstance(body.get("ref_ids"), list) else []
    if not ref_ids:
        return JSONResponse({"error": "ref_ids required"}, status_code=400)
    return {"details": arena.detail_lookup(ref_ids)}


@router.get("/{arena_id}/events")
async def room_events(arena_id: str, start_index: int = 0):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    DiscussionStatus = d["DiscussionStatus"]
    _format_room_sse_event = d["_format_room_sse_event"]
    _sse_event = d["_sse_event"]

    async def event_stream():
        idx = max(0, start_index)
        idle_count = 0
        max_idle = 600
        while True:
            batch, idx = arena.get_events_since(idx)
            if batch:
                idle_count = 0
                for event in batch:
                    yield _format_room_sse_event(event)
            else:
                idle_count += 1
                yield ": keepalive\n\n"
                if idle_count >= max_idle:
                    yield _sse_event({"type": "done", "data": "timeout"})
                    return
            await asyncio.sleep(0.5)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ── Work Items ──

@router.post("/{arena_id}/work-items")
async def create_arena_work_item(arena_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    title = str(body.get("title") or "").strip()
    if not title:
        return JSONResponse({"error": "title required"}, status_code=400)
    assigned_profile_id = str(body.get("assigned_agent_profile_id") or "").strip()
    if assigned_profile_id and not d["_get_agent_profile"](assigned_profile_id):
        return JSONResponse({"error": f"agent profile not found: {assigned_profile_id}"}, status_code=400)

    item = arena.add_work_item(
        title=title,
        description=str(body.get("description") or ""),
        assigned_agent_profile_id=assigned_profile_id,
        depends_on=body.get("depends_on") if isinstance(body.get("depends_on"), list) else [],
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
    )
    return {"arena": arena.to_summary(), "work_item": item.to_dict()}


@router.post("/{arena_id}/work-items/{work_item_id}")
async def update_arena_work_item(arena_id: str, work_item_id: str, request: Request):
    d = _get_arena_deps()
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    assigned_profile_id = body.get("assigned_agent_profile_id")
    if assigned_profile_id is not None:
        assigned_profile_id = str(assigned_profile_id).strip()
        if assigned_profile_id and not d["_get_agent_profile"](assigned_profile_id):
            return JSONResponse({"error": f"agent profile not found: {assigned_profile_id}"}, status_code=400)

    try:
        item = arena.update_work_item(
            work_item_id,
            title=body.get("title") if "title" in body else None,
            description=body.get("description") if "description" in body else None,
            status=body.get("status") if "status" in body else None,
            assigned_agent_profile_id=assigned_profile_id if "assigned_agent_profile_id" in body else None,
            depends_on=body.get("depends_on") if isinstance(body.get("depends_on"), list) else None,
            metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
        )
    except KeyError:
        return JSONResponse({"error": "work item not found"}, status_code=404)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)

    return {"arena": arena.to_summary(), "work_item": item.to_dict()}


@router.post("/{arena_id}/artifacts")
async def create_arena_artifact(arena_id: str, request: Request):
    d = _get_arena_deps()
    ArtifactKind = d["ArtifactKind"]
    arena = d["get_arena_manager"]().get_arena(arena_id)
    if not arena:
        return JSONResponse({"error": "arena not found"}, status_code=404)

    body = await request.json()
    title = str(body.get("title") or "").strip()
    content = str(body.get("content") or "")
    if not title and not content:
        return JSONResponse({"error": "title or content required"}, status_code=400)

    kind_raw = str(body.get("kind") or ArtifactKind.NOTE.value).strip()
    try:
        ArtifactKind(kind_raw)
    except ValueError:
        return JSONResponse({"error": f"invalid artifact kind: {kind_raw}"}, status_code=400)

    work_item_id = str(body.get("work_item_id") or "").strip()
    if work_item_id and not arena.get_work_item(work_item_id):
        return JSONResponse({"error": "work item not found"}, status_code=404)

    artifact = arena.add_artifact(
        kind=kind_raw,
        title=title or kind_raw.title(),
        content=content,
        work_item_id=work_item_id,
        created_by=str(body.get("created_by") or ""),
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
    )
    return {"arena": arena.to_summary(), "artifact": artifact.to_dict()}
