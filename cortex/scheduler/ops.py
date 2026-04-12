"""
Scheduler operations — public API surface.

Exposes start / stop / status / run / dispatch_log while delegating
heavy lifting to timer.py and store.py.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from cortex.arena import WorkItemStatus
from cortex.scheduler.state import (
    DispatchRecord,
    SchedulerConfig,
    SchedulerEvent,
    SchedulerState,
)
from cortex.scheduler.store import SchedulerStore
from cortex.scheduler.timer import (
    dispatch_work_item,
    recover_missed_jobs,
    timer_loop,
    watchdog_loop,
)

logger = logging.getLogger(__name__)


async def start(state: SchedulerState) -> None:
    """
    Start the scheduler: initialise store, recover missed jobs,
    and launch the timer + watchdog loops.
    """
    if state.running:
        logger.warning("Scheduler already running — ignoring duplicate start()")
        return

    # Initialise SQLite store
    if state.config.store_path:
        state.store = SchedulerStore(state.config.store_path)
        logger.info("Scheduler store opened at %s", state.config.store_path)
    else:
        logger.warning("Scheduler running without persistence (no store_path configured)")

    state.emit_event(SchedulerEvent(event_type="starting"))
    state.running = True  # Set BEFORE launching loops

    # Recover missed jobs from previous run (non-blocking)
    try:
        recovered = await recover_missed_jobs(state)
        if recovered:
            logger.info("Recovered %d missed jobs on startup", recovered)
    except (OSError, ValueError, KeyError) as e:
        logger.error("Missed job recovery failed: %s", e, exc_info=True)

    # Launch the timer loop
    state.timer_task = asyncio.create_task(
        timer_loop(state),
        name="scheduler:timer",
    )

    # Launch the watchdog
    state.watchdog_task = asyncio.create_task(
        watchdog_loop(state),
        name="scheduler:watchdog",
    )

    state.emit_event(SchedulerEvent(
        event_type="started",
        detail=f"poll={state.config.poll_interval_s}s max_concurrent={state.config.max_concurrent}",
    ))


async def stop(state: SchedulerState, *, timeout: float = 30.0) -> None:
    """
    Gracefully stop the scheduler.

    Order is critical to prevent "ghost tasks":
      1. Signal loops to stop (state.running = False)
      2. Cancel timer + watchdog FIRST (stop spawning new tasks)
      3. THEN drain in-flight dispatches (no new ones can appear)
      4. Close store (safe — all tasks are done)
    """
    if not state.running and not state.timer_task and not state.watchdog_task:
        return

    state.running = False
    state.emit_event(SchedulerEvent(event_type="stopping"))

    # ── Step 1: Cancel timer and watchdog FIRST ─────────────────────
    # This guarantees no NEW tasks can be spawned via create_task().
    # Without this, timer_loop could spawn a "ghost task" that escapes
    # the _in_progress snapshot below.
    for task_ref, name in [
        (state.timer_task, "timer"),
        (state.watchdog_task, "watchdog"),
    ]:
        if task_ref and not task_ref.done():
            task_ref.cancel()
            try:
                await task_ref
            except asyncio.CancelledError:
                pass
            logger.debug("Scheduler %s task cancelled", name)

    state.timer_task = None
    state.watchdog_task = None

    # ── Step 2: Drain in-flight dispatches ──────────────────────────
    # Now that no new tasks can be spawned, snapshot is guaranteed complete.
    # Yield once to let any just-created tasks register in _in_progress.
    await asyncio.sleep(0)

    if state._in_progress:
        logger.info(
            "Waiting for %d in-progress tasks to finish (timeout=%.0fs)",
            len(state._in_progress), timeout,
        )
        in_flight = list(state._in_progress.values())
        done, pending = await asyncio.wait(
            in_flight,
            timeout=timeout,
            return_when=asyncio.ALL_COMPLETED,
        )
        if pending:
            logger.warning("Force-cancelling %d tasks after timeout", len(pending))
            for task in pending:
                task.cancel()
            # Wait for cancellation to propagate
            await asyncio.gather(*pending, return_exceptions=True)

    # ── Step 3: Emit final event then close store ───────────────────
    state.emit_event(SchedulerEvent(event_type="stopped"))

    if state.store:
        state.store.close()
        state.store = None

    logger.info("Scheduler stopped")


async def status(state: SchedulerState) -> dict[str, Any]:
    """Return comprehensive scheduler status."""
    base = state.stats()
    if state.store:
        base["store_stats"] = await state.store.adispatch_log_stats()
        all_js = await state.store.aload_all_job_states()
        base["job_states"] = [js.to_dict() for js in all_js]
    base["recent_events"] = state.recent_events(limit=20)
    return base


async def run(
    state: SchedulerState,
    work_item_id: str,
    *,
    mode: str = "due",
) -> dict[str, Any]:
    """
    Manually trigger a single work-item dispatch.

    mode="due"  — only runs if the item is READY
    mode="force" — runs regardless of current status

    The dispatch is tracked in _in_progress so watchdog and stop()
    can see it.
    """
    for a_dict in state.arena_manager.list_arenas():
        arena = state.arena_manager.get_arena(a_dict["arena_id"])
        if not arena:
            continue
        wi = arena.get_work_item(work_item_id)
        if not wi:
            continue

        if mode != "force" and wi.status != WorkItemStatus.READY:
            return {"ok": True, "ran": False, "reason": "not_ready", "status": wi.status.value}

        # Atomically check and register in _in_progress under Lock
        # to prevent TOCTOU race with _guarded_dispatch
        task = asyncio.current_task()
        async with state._lock:
            if work_item_id in state._in_progress:
                return {"ok": True, "ran": False, "reason": "already_running"}
            if task:
                state._in_progress[work_item_id] = task
        try:
            record = await dispatch_work_item(state, arena, wi)
            return {"ok": True, "ran": True, "record": record.to_dict()}
        except asyncio.CancelledError:
            return {"ok": True, "ran": False, "reason": "cancelled"}
        except (OSError, ValueError, RuntimeError) as e:
            return {"ok": False, "error": str(e)}
        finally:
            async with state._lock:
                state._in_progress.pop(work_item_id, None)

    return {"ok": False, "error": "work_item_not_found"}


def dispatch_log(
    state: SchedulerState,
    *,
    limit: int = 50,
    work_item_id: str | None = None,
    arena_id: str | None = None,
) -> list[dict[str, Any]]:
    """Query dispatch history from the persistent store."""
    if not state.store:
        return []
    return state.store.query_dispatch_log(
        limit=limit,
        work_item_id=work_item_id,
        arena_id=arena_id,
    )
