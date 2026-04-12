"""
User schedules routes — CRUD and manual trigger for scheduled tasks.
"""

import asyncio
import logging
import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/schedules", tags=["schedules"])


def _get_schedule_store(request: Request):
    """Get the scheduler store from the running app instance.

    Uses request.app (the actual FastAPI instance serving this request)
    instead of `from server import app` to avoid the __main__ vs server
    module duplication problem with uvicorn.
    """
    scheduler = getattr(request.app.state, "scheduler", None)
    if not scheduler or not scheduler.state.store:
        return None
    return scheduler.state.store


@router.get("")
async def list_schedules(request: Request):
    store = _get_schedule_store(request)
    if not store:
        return JSONResponse({"error": "scheduler not available"}, status_code=503)
    schedules = await store.alist_schedules()
    return {"schedules": [s.to_dict() for s in schedules]}


@router.post("")
async def create_schedule(request: Request):
    store = _get_schedule_store(request)
    if not store:
        return JSONResponse({"error": "scheduler not available"}, status_code=503)
    body = await request.json()
    from cortex.scheduler.state import UserSchedule
    from cortex.scheduler.schedule import compute_next_run_at
    try:
        interval_s = float(body.get("interval_s", body.get("intervalS", 0)) or 0)
        run_at = float(body.get("run_at", body.get("runAt", 0)) or 0)
    except (ValueError, TypeError):
        return JSONResponse({"error": "interval_s and run_at must be numbers"}, status_code=400)
    cron_expr = str(body.get("cron_expr", body.get("cronExpr", "")) or "")
    schedule_kind = str(body.get("schedule_kind", body.get("scheduleKind", "simple")) or "simple")
    if schedule_kind == "cron" and cron_expr:
        try:
            from croniter import croniter
            croniter(cron_expr)
        except (ValueError, TypeError, KeyError) as e:
            return JSONResponse({"error": f"Invalid cron expression: {e}"}, status_code=400)
    schedule = UserSchedule(
        id=str(uuid.uuid4()),
        type=body.get("type", "task"),
        title=body.get("title", ""),
        prompt=body.get("prompt", ""),
        time=body.get("time", "09:00"),
        date=body.get("date", ""),
        repeat=body.get("repeat", "daily"),
        schedule_kind=schedule_kind,
        cron_expr=cron_expr,
        timezone=body.get("timezone", ""),
        interval_s=interval_s,
        run_at=run_at,
        enabled=body.get("enabled", True),
        notify_feishu=body.get("notify_feishu", body.get("notifyFeishu", False)),
        source=str(body.get("source", "manual") or "manual"),
        category=str(body.get("category", "") or ""),
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
    )
    if not schedule.title:
        return JSONResponse({"error": "title is required"}, status_code=400)
    schedule.next_run_at = compute_next_run_at(schedule)
    await store.asave_schedule(schedule)
    return {"ok": True, "schedule": schedule.to_dict()}


@router.put("/{schedule_id}")
async def update_schedule(schedule_id: str, request: Request):
    store = _get_schedule_store(request)
    if not store:
        return JSONResponse({"error": "scheduler not available"}, status_code=503)
    existing = await store.aload_schedule(schedule_id)
    if not existing:
        return JSONResponse({"error": "schedule not found"}, status_code=404)
    body = await request.json()
    existing.type = body.get("type", existing.type)
    existing.title = body.get("title", existing.title)
    existing.prompt = body.get("prompt", existing.prompt)
    existing.time = body.get("time", existing.time)
    existing.date = body.get("date", existing.date)
    existing.repeat = body.get("repeat", existing.repeat)
    if "schedule_kind" in body or "scheduleKind" in body:
        existing.schedule_kind = body.get("schedule_kind", body.get("scheduleKind", existing.schedule_kind))
    if "cron_expr" in body or "cronExpr" in body:
        existing.cron_expr = str(body.get("cron_expr", body.get("cronExpr", existing.cron_expr)) or "")
    if "timezone" in body:
        existing.timezone = body.get("timezone", existing.timezone)
    if "interval_s" in body or "intervalS" in body:
        try:
            existing.interval_s = float(body.get("interval_s", body.get("intervalS", existing.interval_s)) or 0)
        except (ValueError, TypeError):
            return JSONResponse({"error": "interval_s must be a number"}, status_code=400)
    if "run_at" in body or "runAt" in body:
        try:
            existing.run_at = float(body.get("run_at", body.get("runAt", existing.run_at)) or 0)
        except (ValueError, TypeError):
            return JSONResponse({"error": "run_at must be a number"}, status_code=400)
    if existing.schedule_kind == "cron" and existing.cron_expr:
        try:
            from croniter import croniter
            croniter(existing.cron_expr)
        except (ValueError, TypeError, KeyError) as e:
            return JSONResponse({"error": f"Invalid cron expression: {e}"}, status_code=400)
    if "enabled" in body:
        existing.enabled = body["enabled"]
    if "notify_feishu" in body or "notifyFeishu" in body:
        existing.notify_feishu = body.get("notify_feishu", body.get("notifyFeishu", existing.notify_feishu))
    if "source" in body:
        existing.source = str(body.get("source") or existing.source)
    if "category" in body:
        existing.category = str(body.get("category") or "")
    if "metadata" in body and isinstance(body.get("metadata"), dict):
        existing.metadata = body["metadata"]
    from cortex.scheduler.schedule import compute_next_run_at
    existing.next_run_at = compute_next_run_at(existing)
    await store.asave_schedule(existing)
    return {"ok": True, "schedule": existing.to_dict()}


@router.delete("/{schedule_id}")
async def delete_schedule(schedule_id: str, request: Request):
    store = _get_schedule_store(request)
    if not store:
        return JSONResponse({"error": "scheduler not available"}, status_code=503)
    deleted = await store.adelete_schedule(schedule_id)
    if not deleted:
        return JSONResponse({"error": "schedule not found"}, status_code=404)
    return {"ok": True}


@router.post("/{schedule_id}/run")
async def run_schedule(schedule_id: str, request: Request):
    """Manually trigger a schedule immediately."""
    store = _get_schedule_store(request)
    if not store:
        return JSONResponse({"error": "scheduler not available"}, status_code=503)
    schedule = await store.aload_schedule(schedule_id)
    if not schedule:
        return JSONResponse({"error": "schedule not found"}, status_code=404)

    schedule.last_run_at = time.time()
    await store.asave_schedule(schedule)

    if schedule.type == "planner":
        try:
            runner = getattr(request.app.state, "run_proactive_planner", None)
            if not runner:
                return JSONResponse({"error": "planner runner not available"}, status_code=503)
            result = await runner(schedule)
            return {"ok": True, "type": "planner", "result": result}
        except Exception as e:
            logger.error("Failed to run planner task %s: %s", schedule_id, e)
            return JSONResponse({"error": str(e)}, status_code=500)
    elif schedule.type == "task" and schedule.prompt:
        try:
            from server import _run_scheduled_prompt
            result = await _run_scheduled_prompt(schedule)
            return {"ok": True, "type": "task", "result": result}
        except Exception as e:
            logger.error("Failed to run scheduled task %s: %s", schedule_id, e)
            return JSONResponse({"error": str(e)}, status_code=500)
    else:
        return {"ok": True, "type": "reminder", "schedule": schedule.to_dict()}
