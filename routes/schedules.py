"""User schedules routes.

The built-in scheduler/cron subsystem was removed from the core to keep the
engine minimal (see README "Design Philosophy"). These endpoints are kept as
explicit 503 stubs so existing UI clients degrade gracefully instead of
hitting 404s. Use a system-level scheduler (cron/launchd) or an external
orchestrator to drive recurring agent runs.
"""

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/schedules", tags=["schedules"])

_DISABLED = {"error": "scheduler removed", "detail": "The built-in scheduler was removed. Use an external scheduler (cron/launchd) to trigger agent runs."}


def _unavailable() -> JSONResponse:
    return JSONResponse(_DISABLED, status_code=503)


@router.get("")
async def list_schedules() -> JSONResponse:
    return _unavailable()


@router.post("")
async def create_schedule() -> JSONResponse:
    return _unavailable()


@router.put("/{schedule_id}")
async def update_schedule(schedule_id: str) -> JSONResponse:
    return _unavailable()


@router.delete("/{schedule_id}")
async def delete_schedule(schedule_id: str) -> JSONResponse:
    return _unavailable()


@router.post("/{schedule_id}/run")
async def run_schedule(schedule_id: str) -> JSONResponse:
    return _unavailable()
