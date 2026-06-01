"""User schedules REST routes — CRUD and manual trigger backed by CortexDB."""

from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cortex.schedules.schedule import UserSchedule, compute_next_run_at, schedule_from_request
from routes.deps import mimosa

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/schedules", tags=["schedules"])


def _get_db(request: Request):
    return mimosa(request).cortex_db


@router.get("")
async def list_schedules(request: Request):
    db = _get_db(request)
    rows = db.list_schedules()
    return {"schedules": [UserSchedule.from_db_row(r).to_dict() for r in rows]}


@router.post("")
async def create_schedule(request: Request):
    db = _get_db(request)
    body = await request.json()
    if not (body.get("title") or "").strip():
        return JSONResponse({"error": "title is required"}, status_code=400)

    try:
        schedule = schedule_from_request(body)
        if schedule.schedule_kind == "cron" and schedule.cron_expr:
            pass

        db.add_schedule(schedule.to_db_row())
        return {"ok": True, "schedule": schedule.to_dict()}
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.put("/{schedule_id}")
async def update_schedule(schedule_id: str, request: Request):
    db = _get_db(request)
    existing_row = db.get_schedule(schedule_id)
    if not existing_row:
        return JSONResponse({"error": "schedule not found"}, status_code=404)

    existing = UserSchedule.from_db_row(existing_row)
    body = await request.json()

    merged_body = {**existing.to_dict(), **body}
    
    # Track if any time-related fields were modified
    time_fields = {
        "interval_s", "intervalS", "cron_expr", "cronExpr", 
        "time", "date", "run_at", "runAt", "schedule_kind", 
        "scheduleKind", "repeat", "timezone"
    }
    time_changed = any(k in body for k in time_fields)
    
    try:
        updated_schedule = schedule_from_request(merged_body, schedule_id=existing.id)
        
        # If no time fields were changed (e.g. just toggling enabled or title), preserve existing next_run
        # UNLESS the schedule was disabled and is now re-enabled
        was_enabled = existing.enabled
        is_enabled = updated_schedule.enabled
        if not time_changed and (was_enabled == is_enabled):
            updated_schedule.next_run = existing.next_run
            
        db.add_schedule(updated_schedule.to_db_row())
        return {"ok": True, "schedule": updated_schedule.to_dict()}
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.delete("/{schedule_id}")
async def delete_schedule(schedule_id: str, request: Request):
    db = _get_db(request)
    if not db.delete_schedule(schedule_id):
        return JSONResponse({"error": "schedule not found"}, status_code=404)
    return {"ok": True}


@router.post("/{schedule_id}/run")
async def run_schedule(schedule_id: str, request: Request):
    """Manually trigger a schedule immediately (fire-and-forget agent run)."""
    db = _get_db(request)
    row = db.get_schedule(schedule_id)
    if not row:
        return JSONResponse({"error": "schedule not found"}, status_code=404)

    schedule = UserSchedule.from_db_row(row)
    if not schedule.prompt and schedule.type == "task":
        return JSONResponse({"error": "schedule has no prompt"}, status_code=400)

    from cortex.core.scheduler import trigger_schedule_row

    success = await trigger_schedule_row(row, resolve_state=lambda: mimosa(request))
    if not success:
        return JSONResponse({"error": "Failed to trigger schedule: runner failed or model missing"}, status_code=500)

    return {
        "ok": True,
        "type": schedule.type,
        "message": "Schedule triggered",
    }
