"""Background scheduler loop for Cortex."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Awaitable

from cortex.schedules.schedule import UserSchedule, ScheduleTickAction
from cortex.state.db import CortexDB

logger = logging.getLogger(__name__)

TriggerRunner = Callable[[dict[str, Any]], Awaitable[bool]]


async def trigger_headless_agent_run(
    cascade_id: str,
    agent_id: str,
    prompt: str,
    system_prompt_append: str,
    *,
    resolve_state: Callable[[], Any],
) -> bool:
    """Instantiate a headless runner for the given session and run it."""
    from cortex.streaming.runner import StreamingAgentRunner

    state = resolve_state()
    model, _ = state.resolve_runner_model(None, agent_id=agent_id)
    if not model:
        logger.error("No model available for headless execution in session %s", cascade_id)
        return False

    runner = StreamingAgentRunner(
        model=model,
        cascade_id=cascade_id,
        system_prompt_append=system_prompt_append,
        agent_id=agent_id,
        deps=state.build_runner_deps(),
        is_background=True,
    )
    try:
        await runner.run_headless(prompt)
        return True
    except Exception as e:
        logger.error("Headless runner execution failed: %s", e)
        return False


async def trigger_schedule_row(schedule: dict[str, Any], *, resolve_state) -> bool:
    """Instantiate a headless runner for the given schedule row and run it."""
    cascade_id = schedule.get("cascade_id") or "scheduled_task"
    agent_id = schedule.get("agent_id") or ""
    agent_prompt = f"[Scheduled Task Triggered]\nInstruction: {schedule['prompt']}"
    system_prompt_append = (
        "You are awakened by a scheduled background task. Process the prompt immediately."
    )
    return await trigger_headless_agent_run(
        cascade_id=cascade_id,
        agent_id=agent_id,
        prompt=agent_prompt,
        system_prompt_append=system_prompt_append,
        resolve_state=resolve_state,
    )


async def process_due_schedules(
    db: CortexDB,
    now: float,
    *,
    trigger: TriggerRunner,
) -> int:
    """Evaluate due rows and invoke *trigger* for each that should fire. Returns fire count."""
    fired = 0
    for row in db.get_due_schedules(now):
        schedule = UserSchedule.from_db_row(row)
        action = schedule.evaluate_tick(now)
        
        success = True
        if action.should_trigger:
            success = await trigger(row)
            if success:
                fired += 1
            
        if success:
            _apply_tick(db, row, action)
            
    return fired


def _apply_tick(db: CortexDB, schedule: dict[str, Any], action: ScheduleTickAction) -> None:
    sid = schedule["id"]
    if action.delete_after:
        db.delete_schedule(sid)
        return
    if action.next_run is not None and action.iterations is not None:
        db.update_schedule_next_run(sid, action.next_run, action.iterations)


async def scheduler_loop() -> None:
    """Main background loop for processing schedules."""
    logger.info("Scheduler loop started.")
    from cortex.state.db import get_db
    from host.app_state import get_mimosa_state

    async def _trigger(schedule: dict[str, Any]) -> bool:
        return await trigger_schedule_row(schedule, resolve_state=get_mimosa_state)

    while True:
        try:
            await process_due_schedules(get_db(), time.time(), trigger=_trigger)
        except Exception as e:
            logger.error("Error in scheduler loop: %s", e)
        await asyncio.sleep(1)
