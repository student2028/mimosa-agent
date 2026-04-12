"""
Proactive scheduler helpers.

Nightly planner flow:
  1. Collect recent memory + checkpoint-backed user inputs.
  2. Ask the utility model for reminder/followup/action schedules.
  3. Upsert planner-managed schedules into the existing store.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any

from cortex.llm.message import ChatMessage
from cortex.scheduler.schedule import compute_next_run_at
from cortex.scheduler.state import UserSchedule

logger = logging.getLogger(__name__)

PLANNER_SCHEDULE_ID = "system:proactive-nightly-planner"
PLANNER_SCHEDULE_PREFIX = "planner:"
MAX_PLANNED_SCHEDULES = 6
_VALID_REPEAT = {"once", "daily", "weekdays", "weekly"}
_VALID_CATEGORY = {"reminder", "followup", "action"}
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_SCHEDULE_KEY_RE = re.compile(r"[^a-z0-9-]+")

_PLANNER_SYSTEM_PROMPT = """You are maintaining proactive assistant schedules.

You receive:
- recent memories,
- recent checkpoint-backed user inputs,
- existing schedules.

Create only grounded, helpful schedules for:
- reminder
- followup
- action

Rules:
- Return JSON only.
- Return an array of objects.
- Each object must include: schedule_key, title, prompt, category, repeat, time, context_query, reason.
- schedule_key must be stable, lowercase, slug-like.
- category must be one of reminder, followup, action.
- repeat must be one of once, daily, weekdays, weekly.
- time must be HH:MM in 24h time.
- Keep prompts internal-only: no sending messages, no contacting users, no external outreach.
- Do not duplicate manual schedules that already cover the same job.
- If nothing is worth scheduling, return [].
"""

_PLANNER_METADATA_KIND = "planner_kind"
_PLANNER_METADATA_LAST_SUCCESS_AT = "last_success_at"
_PLANNER_METADATA_LAST_CHECKED_AT = "last_checked_at"
_PLANNER_METADATA_LAST_ERROR = "last_error"
_PLANNER_METADATA_LAST_SKIP_REASON = "last_skip_reason"
_PLANNER_METADATA_LAST_SIGNAL_AT = "last_signal_at"


@dataclass
class PlannedSchedule:
    schedule_key: str
    title: str
    prompt: str
    category: str
    repeat: str = "daily"
    time: str = "09:00"
    date: str = ""
    context_query: str = ""
    reason: str = ""
    enabled: bool = True


def build_planned_schedule_id(schedule_key: str) -> str:
    cleaned = _normalize_schedule_key(schedule_key)
    return f"{PLANNER_SCHEDULE_PREFIX}{cleaned}"


def build_schedule_execution_prompt(schedule: UserSchedule) -> str:
    metadata = schedule.metadata or {}
    reason = str(metadata.get("reason") or "").strip()
    context_query = str(metadata.get("context_query") or "").strip()
    category = _normalize_category(schedule.category)
    task_title = schedule.title.strip() or schedule.id
    task_prompt = schedule.prompt.strip() or "Review relevant memory and update internal state."

    if schedule.source != "planner":
        return task_prompt

    parts = [
        "You are running a scheduled proactive task.",
        f"Task title: {task_title}",
        f"Task category: {category or 'task'}",
    ]
    if reason:
        parts.append(f"Planner reason: {reason}")
    if context_query:
        parts.append(f"Memory focus: {context_query}")
    parts.append(
        "Execution policy: internal actions only. Work inside memory, schedules, and the current workspace. "
        "Do not contact users or external services unless the schedule instructions explicitly require it."
    )
    parts.append(f"Task instructions:\n{task_prompt}")
    return "\n\n".join(parts).strip()


def ensure_nightly_planner_schedule(
    store: Any,
    *,
    time_of_day: str = "22:00",
    timezone: str = "",
) -> UserSchedule:
    existing = store.load_schedule(PLANNER_SCHEDULE_ID)
    metadata = dict(existing.metadata or {}) if existing is not None else {}
    metadata[_PLANNER_METADATA_KIND] = "nightly"
    schedule = UserSchedule(
        id=PLANNER_SCHEDULE_ID,
        type="planner",
        title="Nightly proactive planner",
        prompt="",
        time=_normalize_time(time_of_day),
        repeat="daily",
        timezone=timezone,
        enabled=existing.enabled if existing is not None else True,
        notify_feishu=False,
        last_run_at=existing.last_run_at if existing is not None else None,
        max_runs=0,
        total_runs=existing.total_runs if existing is not None else 0,
        source="system",
        category="planner",
        metadata=metadata,
        created_at=existing.created_at if existing is not None else time.time(),
    )
    schedule.next_run_at = compute_next_run_at(schedule)
    store.save_schedule(schedule)
    return schedule


def parse_planned_schedules(raw: str) -> list[PlannedSchedule] | None:
    cleaned = _strip_fences(raw)
    if not cleaned:
        return []
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        logger.warning("Proactive planner returned invalid JSON")
        return None

    if isinstance(payload, dict):
        payload = payload.get("schedules", [])
    if not isinstance(payload, list):
        return None

    planned: list[PlannedSchedule] = []
    seen_ids: set[str] = set()
    for item in payload[:MAX_PLANNED_SCHEDULES]:
        if not isinstance(item, dict):
            continue
        schedule_key = _normalize_schedule_key(item.get("schedule_key", ""))
        title = str(item.get("title") or "").strip()
        prompt = str(item.get("prompt") or "").strip()
        category = _normalize_category(item.get("category", ""))
        if not schedule_key or not title or not prompt or not category:
            continue
        schedule_id = build_planned_schedule_id(schedule_key)
        if schedule_id in seen_ids:
            continue
        seen_ids.add(schedule_id)
        planned.append(
            PlannedSchedule(
                schedule_key=schedule_key,
                title=title,
                prompt=prompt,
                category=category,
                repeat=_normalize_repeat(item.get("repeat", "daily")),
                time=_normalize_time(item.get("time", "09:00")),
                date=str(item.get("date") or "").strip(),
                context_query=str(item.get("context_query") or "").strip(),
                reason=str(item.get("reason") or "").strip(),
                enabled=bool(item.get("enabled", True)),
            )
        )
    return planned


def apply_planned_schedules(
    store: Any,
    planned: list[PlannedSchedule],
    *,
    now: float | None = None,
) -> dict[str, int]:
    now = now or time.time()
    existing_schedules = store.list_schedules()
    existing_planner = {
        s.id: s
        for s in existing_schedules
        if s.source == "planner" and s.id != PLANNER_SCHEDULE_ID
    }

    desired_ids: set[str] = set()
    created = 0
    updated = 0
    disabled = 0

    for item in planned:
        schedule_id = build_planned_schedule_id(item.schedule_key)
        desired_ids.add(schedule_id)
        existing = existing_planner.get(schedule_id)

        schedule = UserSchedule(
            id=schedule_id,
            type="task",
            title=item.title,
            prompt=item.prompt,
            time=_normalize_time(item.time),
            date=item.date,
            repeat=_normalize_repeat(item.repeat),
            schedule_kind="simple",
            enabled=(existing.enabled if existing is not None else item.enabled),
            notify_feishu=False,
            last_run_at=existing.last_run_at if existing is not None else None,
            cascade_id="",
            max_runs=(1 if _normalize_repeat(item.repeat) == "once" else 0),
            total_runs=existing.total_runs if existing is not None else 0,
            source="planner",
            category=item.category,
            metadata={
                "planner_key": item.schedule_key,
                "context_query": item.context_query,
                "reason": item.reason,
                "planned_at": now,
            },
            created_at=existing.created_at if existing is not None else now,
        )
        schedule.next_run_at = compute_next_run_at(schedule, now)

        if existing is None:
            created += 1
        elif _schedule_changed(existing, schedule):
            updated += 1

        store.save_schedule(schedule)

    for schedule_id, schedule in existing_planner.items():
        if schedule_id in desired_ids or not schedule.enabled:
            continue
        store.disable_schedule(schedule_id)
        disabled += 1

    return {
        "planned": len(planned),
        "created": created,
        "updated": updated,
        "disabled": disabled,
    }


async def run_proactive_planner(
    store: Any,
    memory_manager: Any,
    session_manager: Any,
    *,
    llm_client: Any,
    model: str,
) -> dict[str, Any]:
    if store is None:
        return {"planned": 0, "created": 0, "updated": 0, "disabled": 0, "error": "no_store"}
    if llm_client is None or not model:
        return {"planned": 0, "created": 0, "updated": 0, "disabled": 0, "error": "no_llm"}

    planner_schedule = store.load_schedule(PLANNER_SCHEDULE_ID)
    last_success_at = _planner_schedule_timestamp(
        planner_schedule,
        _PLANNER_METADATA_LAST_SUCCESS_AT,
    )
    checked_at = time.time()
    snapshot = build_planner_snapshot(
        store,
        memory_manager,
        session_manager,
        since_timestamp=last_success_at,
    )
    if not snapshot.get("has_new_signal"):
        _update_planner_schedule_metadata(
            store,
            checked_at=checked_at,
            skip_reason="no_new_signal",
            signal_at=snapshot.get("latest_signal_at"),
        )
        return {
            "planned": 0,
            "created": 0,
            "updated": 0,
            "disabled": 0,
            "skipped": True,
            "reason": "no_new_signal",
            "signal_counts": snapshot.get("signal_counts", {}),
        }
    try:
        result = await llm_client.request_chat_completion_async(
            messages=[
                ChatMessage.system(_PLANNER_SYSTEM_PROMPT),
                ChatMessage.user(json.dumps(snapshot, ensure_ascii=False, indent=2)),
            ],
            model=model,
            temperature=0.0,
            max_tokens=1400,
            stream=False,
        )
    except Exception as e:
        logger.warning("Nightly proactive planner request failed: %s", e)
        _update_planner_schedule_metadata(
            store,
            checked_at=checked_at,
            error=str(e),
            signal_at=snapshot.get("latest_signal_at"),
        )
        return {"planned": 0, "created": 0, "updated": 0, "disabled": 0, "error": str(e)}

    raw = ""
    if result and getattr(result, "message", None):
        raw = str(result.message.content or "")
    parsed = parse_planned_schedules(raw)
    if parsed is None:
        _update_planner_schedule_metadata(
            store,
            checked_at=checked_at,
            error="invalid_json",
            signal_at=snapshot.get("latest_signal_at"),
        )
        return {"planned": 0, "created": 0, "updated": 0, "disabled": 0, "error": "invalid_json"}

    summary = apply_planned_schedules(store, parsed)
    _update_planner_schedule_metadata(
        store,
        checked_at=checked_at,
        success_at=checked_at,
        signal_at=snapshot.get("latest_signal_at") or checked_at,
    )
    summary["raw_response"] = raw
    summary["signal_counts"] = snapshot.get("signal_counts", {})
    return summary


def build_planner_snapshot(
    store: Any,
    memory_manager: Any,
    session_manager: Any,
    *,
    memory_limit: int = 30,
    session_limit: int = 4,
    inputs_per_session: int = 2,
    since_timestamp: float | None = None,
) -> dict[str, Any]:
    schedules = []
    if store is not None:
        for schedule in store.list_schedules():
            schedules.append(
                {
                    "id": schedule.id,
                    "title": schedule.title,
                    "type": schedule.type,
                    "time": schedule.time,
                    "repeat": schedule.repeat,
                    "enabled": schedule.enabled,
                    "source": schedule.source,
                    "category": schedule.category,
                }
            )

    memories = []
    active_memories: list[str] = []
    memory_digest = ""
    latest_signal_at = _coerce_timestamp(since_timestamp)
    if memory_manager is not None and hasattr(memory_manager, "get_all_memories"):
        if hasattr(memory_manager, "build_memory_digest"):
            memory_digest = str(memory_manager.build_memory_digest() or "").strip()
        if hasattr(memory_manager, "get_activated_memories"):
            try:
                active_items = memory_manager.get_activated_memories(limit=8, record_access=False)
            except TypeError:
                active_items = memory_manager.get_activated_memories(limit=8)
            for mem in active_items or []:
                content = str(getattr(mem, "content", "") or "").strip()
                if content:
                    active_memories.append(content[:280])

        fetch_limit = max(memory_limit * 5, memory_limit, 50)
        for mem in memory_manager.get_all_memories(limit=fetch_limit):
            updated_at = _coerce_timestamp(getattr(mem, "updated_at", 0))
            if since_timestamp is not None and updated_at and updated_at <= since_timestamp:
                continue
            source = getattr(mem.source, "value", mem.source)
            memories.append(
                {
                    "content": str(mem.content or "")[:280],
                    "tags": list(getattr(mem, "tags", []) or [])[:6],
                    "source": source or "",
                    "updated_at": updated_at,
                }
            )
            latest_signal_at = max(latest_signal_at, updated_at)
            if len(memories) >= memory_limit:
                break

    recent_inputs = _collect_recent_session_inputs(
        session_manager,
        limit_sessions=session_limit,
        per_session=inputs_per_session,
        since_timestamp=since_timestamp,
    )
    for item in recent_inputs:
        latest_signal_at = max(latest_signal_at, _coerce_timestamp(item.get("last_active", 0)))

    signal_counts = {
        "recent_memories": len(memories),
        "recent_session_inputs": len(recent_inputs),
    }
    has_new_signal = any(signal_counts.values())
    if since_timestamp is None and (memory_digest or active_memories):
        has_new_signal = True

    return {
        "generated_at": time.time(),
        "since_timestamp": since_timestamp,
        "memory_digest": memory_digest,
        "active_memories": active_memories,
        "recent_memories": memories,
        "recent_session_inputs": recent_inputs,
        "existing_schedules": schedules,
        "signal_counts": signal_counts,
        "has_new_signal": has_new_signal,
        "latest_signal_at": latest_signal_at,
    }


def _collect_recent_session_inputs(
    session_manager: Any,
    *,
    limit_sessions: int,
    per_session: int,
    since_timestamp: float | None = None,
) -> list[dict[str, Any]]:
    if session_manager is None or not hasattr(session_manager, "list_sessions"):
        return []

    items: list[dict[str, Any]] = []
    for summary in session_manager.list_sessions()[:limit_sessions]:
        cascade_id = str(summary.get("cascade_id") or "").strip()
        if not cascade_id:
            continue
        last_active = _coerce_timestamp(summary.get("last_active", 0))
        if since_timestamp is not None and last_active and last_active <= since_timestamp:
            continue
        session = _load_session_if_available(session_manager, cascade_id)
        trajectory = getattr(session, "trajectory", None) if session is not None else None
        steps = getattr(trajectory, "steps", None) or []
        inputs: list[str] = []
        for step in reversed(steps):
            if getattr(getattr(step, "step_type", None), "value", "") != "user_input":
                continue
            text = str(getattr(step, "output", "") or "").strip()
            if not text:
                continue
            inputs.append(text[:400])
            if len(inputs) >= per_session:
                break
        if not inputs:
            continue
        items.append(
            {
                "cascade_id": cascade_id,
                "title": summary.get("title", ""),
                "last_active": last_active,
                "inputs": list(reversed(inputs)),
            }
        )
    return items


def _load_session_if_available(session_manager: Any, cascade_id: str) -> Any | None:
    session = session_manager.get_session(cascade_id) if hasattr(session_manager, "get_session") else None
    if session is not None:
        return session

    checkpoint_dir = getattr(session_manager, "_checkpoint_dir", "")
    if checkpoint_dir:
        checkpoint_path = os.path.join(checkpoint_dir, f"checkpoint_{cascade_id}.json")
        if os.path.exists(checkpoint_path) and hasattr(session_manager, "get_or_create"):
            return session_manager.get_or_create(cascade_id)
    return None


def _schedule_changed(existing: UserSchedule, desired: UserSchedule) -> bool:
    return any(
        (
            existing.title != desired.title,
            existing.prompt != desired.prompt,
            existing.time != desired.time,
            existing.date != desired.date,
            existing.repeat != desired.repeat,
            existing.enabled != desired.enabled,
            existing.source != desired.source,
            existing.category != desired.category,
            (existing.metadata or {}) != (desired.metadata or {}),
        )
    )


def _normalize_repeat(value: Any) -> str:
    repeat = str(value or "daily").strip().lower()
    return repeat if repeat in _VALID_REPEAT else "daily"


def _normalize_category(value: Any) -> str:
    category = str(value or "").strip().lower()
    return category if category in _VALID_CATEGORY or category == "planner" else ""


def _normalize_time(value: Any) -> str:
    candidate = str(value or "09:00").strip()
    if _TIME_RE.match(candidate):
        hour, minute = candidate.split(":")
        try:
            if 0 <= int(hour) <= 23 and 0 <= int(minute) <= 59:
                return f"{int(hour):02d}:{int(minute):02d}"
        except ValueError:
            pass
    return "09:00"


def _normalize_schedule_key(value: Any) -> str:
    text = str(value or "").strip().lower().replace("_", "-").replace(" ", "-")
    text = _SCHEDULE_KEY_RE.sub("-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    return text[:48]


def _strip_fences(text: str) -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned.rsplit("```", 1)[0]
    return cleaned.strip()


def _coerce_timestamp(value: Any) -> float:
    try:
        ts = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return ts if ts > 0 else 0.0


def _planner_schedule_timestamp(schedule: UserSchedule | None, key: str) -> float:
    if schedule is None:
        return 0.0
    metadata = schedule.metadata or {}
    return _coerce_timestamp(metadata.get(key))


def _update_planner_schedule_metadata(
    store: Any,
    *,
    checked_at: float,
    success_at: float | None = None,
    error: str | None = None,
    skip_reason: str | None = None,
    signal_at: float | None = None,
) -> None:
    if store is None:
        return
    schedule = store.load_schedule(PLANNER_SCHEDULE_ID)
    if schedule is None:
        schedule = ensure_nightly_planner_schedule(store)
    metadata = dict(schedule.metadata or {})
    metadata[_PLANNER_METADATA_KIND] = "nightly"
    metadata[_PLANNER_METADATA_LAST_CHECKED_AT] = checked_at
    if success_at is not None:
        metadata[_PLANNER_METADATA_LAST_SUCCESS_AT] = success_at
        metadata.pop(_PLANNER_METADATA_LAST_ERROR, None)
        metadata.pop(_PLANNER_METADATA_LAST_SKIP_REASON, None)
    elif error:
        metadata[_PLANNER_METADATA_LAST_ERROR] = error
        metadata.pop(_PLANNER_METADATA_LAST_SKIP_REASON, None)
    elif skip_reason:
        metadata[_PLANNER_METADATA_LAST_SKIP_REASON] = skip_reason
        metadata.pop(_PLANNER_METADATA_LAST_ERROR, None)
    if signal_at:
        metadata[_PLANNER_METADATA_LAST_SIGNAL_AT] = signal_at
    schedule.metadata = metadata
    store.save_schedule(schedule)
