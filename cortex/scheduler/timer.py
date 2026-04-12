"""
Scheduler timer — core dispatch loop, timeout, backoff, and watchdog.

This is the brain of the scheduler.  Uses native asyncio primitives
(Semaphore, wait_for, Lock, create_task) for safe concurrent dispatch.

Key capabilities:
  • Concurrent dispatch with asyncio.Semaphore
  • Hard timeout via asyncio.wait_for
  • Exponential backoff on transient errors
  • Watchdog timer that re-arms even when main loop is busy
  • Priority-sorted missed-job recovery on startup
  • All state mutations serialised via asyncio.Lock
  • All SQLite I/O routed through async wrappers (non-blocking)
  • CancelledError safety — running_at always cleaned up
  • Arena persistence after state mutations
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from cortex.arena import (
    Arena,
    ArenaManager,
    ArenaStatus,
    ParticipantKind,
    WorkItem,
    WorkItemStatus,
)
from cortex.scheduler.state import (
    DispatchRecord,
    DispatchStatus,
    JobState,
    SchedulerEvent,
    SchedulerState,
)

logger = logging.getLogger(__name__)

# ── Transient error patterns ────────────────────────────────────────

_TRANSIENT_PATTERNS: dict[str, re.Pattern] = {
    "rate_limit": re.compile(
        r"(rate[_ ]limit|too many requests|429|resource.+exhausted|tokens per day)",
        re.IGNORECASE,
    ),
    "overloaded": re.compile(
        r"(529|overloaded|high demand|temporar(ily|y) overloaded|capacity exceeded)",
        re.IGNORECASE,
    ),
    "network": re.compile(
        r"(network error|econnreset|econnrefused|connection.+refused|fetch failed|socket.+error)",
        re.IGNORECASE,
    ),
    "timeout": re.compile(
        r"(timeout|timed?\s*out|etimedout)",
        re.IGNORECASE,
    ),
    "server_error": re.compile(
        r"(?:HTTP|status|code)\s*(?::|=)?\s*5\d{2}\b",
        re.IGNORECASE,
    ),
}


def is_transient_error(error: str) -> bool:
    """Check whether an error string matches known transient patterns."""
    if not error:
        return False
    return any(pat.search(error) for pat in _TRANSIENT_PATTERNS.values())


def compute_backoff_s(consecutive_errors: int, schedule: list[float]) -> float:
    """Compute backoff delay in seconds for the given error count."""
    if consecutive_errors <= 0:
        return schedule[0] if schedule else 30.0
    idx = min(consecutive_errors - 1, len(schedule) - 1)
    return schedule[max(0, idx)]


# ── Find ready work ─────────────────────────────────────────────────

async def find_ready_work(
    state: SchedulerState,
    *,
    skip_ids: set[str] | None = None,
) -> list[tuple[str, str, WorkItem]]:
    """
    Scan all active/queued arenas for READY work items.

    Returns list of (arena_id, work_item_id, work_item) tuples,
    excluding any items already in-progress.

    Uses batch-loaded job states to avoid O(N) SQLite queries per poll.
    """
    skip = skip_ids or set()
    skip.update(state._in_progress.keys())

    # Batch-load all job states in ONE query, then do in-memory lookups
    backoff_map: dict[str, float | None] = {}
    if state.store:
        all_js = await state.store.aload_all_job_states_map()
        backoff_map = {
            wid: js.next_run_at
            for wid, js in all_js.items()
            if js.next_run_at
        }

    active_statuses = {ArenaStatus.ACTIVE, ArenaStatus.QUEUED}
    now = time.time()
    ready: list[tuple[str, str, WorkItem]] = []

    for a_dict in state.arena_manager.list_arenas():
        status_raw = a_dict.get("status")
        try:
            status = ArenaStatus(status_raw)
        except ValueError:
            continue
        if status not in active_statuses:
            continue

        arena = state.arena_manager.get_arena(a_dict["arena_id"])
        if not arena:
            continue

        for work_item in arena.work_items.values():
            if work_item.work_item_id in skip:
                continue
            if work_item.status == WorkItemStatus.READY:
                # Check backoff window from batch-loaded map
                next_run = backoff_map.get(work_item.work_item_id)
                if next_run and next_run > now:
                    continue  # Still in backoff window
                ready.append((arena.arena_id, work_item.work_item_id, work_item))

    return ready


# ── Resolve agent for work item ─────────────────────────────────────

def _resolve_agent_profile(
    state: SchedulerState,
    work_item: WorkItem,
) -> dict[str, Any] | None:
    """Find the agent profile assigned to the work item."""
    profile_id = work_item.assigned_agent_profile_id
    if not profile_id:
        return None
    profiles = state.load_profiles_fn()
    return next(
        (p for p in profiles
         if p.get("id") == profile_id or p.get("agent_id") == profile_id),
        None,
    )


def _ensure_agent_in_arena(
    arena: Arena,
    profile: dict[str, Any],
) -> str:
    """Add agent to arena if not present, return participant name."""
    participant_name = profile.get("name", "Worker")
    existing = arena.find_participant_by_name(participant_name)
    if not existing:
        arena.add_participant(
            name=participant_name,
            kind=ParticipantKind.AGENT,
            role_prompt=profile.get("prompt", profile.get("role_prompt", "")),
            model=profile.get("model", ""),
            metadata=profile.get("metadata", {}),
        )
        logger.info("Added agent %s to arena %s", participant_name, arena.arena_id)
    return participant_name


# NOTE: No explicit _save_arena needed.
# Arena auto-persists via update_work_item() → append_event() → _persist_callback().
# Previous versions called _save_arena which polluted Arena's event stream
# with redundant 'scheduler.checkpoint' events.


# ── Single work-item dispatch ───────────────────────────────────────

async def dispatch_work_item(
    state: SchedulerState,
    arena: Arena,
    work_item: WorkItem,
) -> DispatchRecord:
    """
    Execute a single work item within its arena.

    Handles:
      • Agent profile resolution & arena injection
      • Hard timeout via asyncio.wait_for
      • CancelledError-safe cleanup (running_at always cleared)
      • Error classification (transient vs permanent)
      • Backoff computation & job_state update
      • Arena persistence after mutations
    """
    start_time = time.time()
    agent_name = ""

    # Resolve agent
    profile = _resolve_agent_profile(state, work_item)
    if not profile:
        logger.warning(
            "Work item %s has no profile assignment — marking BLOCKED",
            work_item.work_item_id,
        )
        arena.update_work_item(work_item.work_item_id, status=WorkItemStatus.BLOCKED)
        return await _make_record(
            state, arena, work_item, agent_name,
            DispatchStatus.SKIPPED, "no_agent_assignment",
            start_time,
        )

    agent_name = _ensure_agent_in_arena(arena, profile)

    # Mark in-progress
    arena.update_work_item(work_item.work_item_id, status=WorkItemStatus.IN_PROGRESS)

    if state.store:
        await _mark_running(state, work_item, arena.arena_id)

    # Execute with timeout — use try/finally to ALWAYS clean up running_at
    status = DispatchStatus.OK
    error = ""
    messages_generated = 0

    try:
        results = await asyncio.wait_for(
            state.run_turns_fn(arena),
            timeout=state.config.job_timeout_s,
        )
        messages_generated = len(results) if results else 0

        # Determine final status
        if results and isinstance(results[-1], dict) and results[-1].get("agent_error"):
            status = DispatchStatus.ERROR
            error = str(results[-1].get("agent_error", ""))
        else:
            status = DispatchStatus.OK

    except asyncio.TimeoutError:
        status = DispatchStatus.TIMEOUT
        error = f"job timed out after {state.config.job_timeout_s}s"
        logger.warning(
            "Work item %s timed out after %.0fs",
            work_item.work_item_id, state.config.job_timeout_s,
        )
    except asyncio.CancelledError:
        status = DispatchStatus.CANCELLED
        error = "cancelled"
        # DO NOT re-raise yet — apply result first to clean up running_at
    except Exception as e:
        status = DispatchStatus.ERROR
        error = str(e)
        logger.error(
            "Dispatch failed for work item %s: %s",
            work_item.work_item_id, e,
        )
    finally:
        # ALWAYS apply result to clean up running_at, even on cancellation
        record = await _apply_result(
            state, arena, work_item, agent_name,
            status, error, messages_generated, start_time,
        )

    # Re-raise CancelledError AFTER cleanup so the task properly cancels
    if status == DispatchStatus.CANCELLED:
        raise asyncio.CancelledError()

    return record


async def _mark_running(state: SchedulerState, work_item: WorkItem, arena_id: str) -> None:
    """Persist the running marker so a crash can detect stale runs."""
    if not state.store:
        return
    async with state._lock:
        js = await state.store.aload_job_state(work_item.work_item_id)
        if not js:
            js = JobState(work_item_id=work_item.work_item_id, arena_id=arena_id)
        js.running_at = time.time()
        await state.store.asave_job_state(js)


async def _apply_result(
    state: SchedulerState,
    arena: Arena,
    work_item: WorkItem,
    agent_name: str,
    status: DispatchStatus,
    error: str,
    messages_generated: int,
    start_time: float,
) -> DispatchRecord:
    """Apply execution result to work item status and persisted job state.

    Lock scope is minimised: only job_state load/save and stats counters
    are inside the Lock.  Arena mutations (update_work_item) happen OUTSIDE
    the Lock to avoid holding it during synchronous disk I/O triggered by
    Arena's persist callback.
    """
    end_time = time.time()
    duration_ms = (end_time - start_time) * 1000

    # ── Phase 1: compute new job state under Lock (no arena I/O) ────
    async with state._lock:
        js = None
        if state.store:
            js = await state.store.aload_job_state(work_item.work_item_id)
        if not js:
            js = JobState(work_item_id=work_item.work_item_id, arena_id=arena.arena_id)

        js.last_run_at = start_time
        js.running_at = None  # ← CRITICAL: always clear running marker
        js.last_duration_ms = duration_ms
        js.last_status = status.value
        js.total_runs += 1

        retry_after_s: float | None = None
        new_wi_status: WorkItemStatus | None = None  # deferred arena mutation

        if status in (DispatchStatus.ERROR, DispatchStatus.TIMEOUT):
            js.consecutive_errors += 1
            js.last_error = error
            state.total_errors += 1

            transient = is_transient_error(error) or status == DispatchStatus.TIMEOUT
            if transient and js.consecutive_errors <= state.config.max_retries:
                backoff = compute_backoff_s(
                    js.consecutive_errors, state.config.backoff_schedule,
                )
                js.next_run_at = end_time + backoff
                retry_after_s = backoff
                new_wi_status = WorkItemStatus.READY
            else:
                js.next_run_at = None
                new_wi_status = WorkItemStatus.FAILED

        elif status == DispatchStatus.CANCELLED:
            js.next_run_at = None
            new_wi_status = WorkItemStatus.READY

        else:  # Success
            js.consecutive_errors = 0
            js.last_error = ""
            js.next_run_at = None
            final_status = WorkItemStatus.COMPLETED
            if hasattr(arena, "task_state") and arena.task_state and getattr(arena.task_state, "open_questions", None):
                final_status = WorkItemStatus.REVIEW
            new_wi_status = final_status

        if state.store:
            await state.store.asave_job_state(js)
        state.total_dispatched += 1

    # ── Phase 2: arena mutation + events OUTSIDE the Lock ───────────
    # update_work_item triggers append_event → _persist_callback (sync I/O),
    # so we do it outside the Lock to avoid blocking other coroutines.
    if new_wi_status is not None:
        arena.update_work_item(work_item.work_item_id, status=new_wi_status)

    # Emit appropriate event
    if status in (DispatchStatus.ERROR, DispatchStatus.TIMEOUT):
        transient = is_transient_error(error) or status == DispatchStatus.TIMEOUT
        if transient and js.consecutive_errors <= state.config.max_retries:
            logger.info(
                "Scheduling retry for %s in %.0fs (attempt %d/%d)",
                work_item.work_item_id, retry_after_s,
                js.consecutive_errors, state.config.max_retries,
            )
            state.emit_event(SchedulerEvent(
                event_type="retry_scheduled",
                arena_id=arena.arena_id,
                work_item_id=work_item.work_item_id,
                agent_name=agent_name,
                detail=f"retry in {retry_after_s:.0f}s, attempt {js.consecutive_errors}/{state.config.max_retries}",
            ))
        else:
            reason = "max retries exhausted" if transient else "permanent error"
            logger.warning(
                "Marking %s as FAILED: %s (%s)",
                work_item.work_item_id, reason, error[:200],
            )
            state.emit_event(SchedulerEvent(
                event_type="failed",
                arena_id=arena.arena_id,
                work_item_id=work_item.work_item_id,
                agent_name=agent_name,
                detail=f"{reason}: {error[:200]}",
            ))
    elif status == DispatchStatus.CANCELLED:
        state.emit_event(SchedulerEvent(
            event_type="cancelled",
            arena_id=arena.arena_id,
            work_item_id=work_item.work_item_id,
            agent_name=agent_name,
            detail="task cancelled, reset to READY",
        ))
    else:
        state.emit_event(SchedulerEvent(
            event_type="completed",
            arena_id=arena.arena_id,
            work_item_id=work_item.work_item_id,
            agent_name=agent_name,
            detail=f"generated {messages_generated} messages in {duration_ms:.0f}ms",
        ))

    record = DispatchRecord(
        arena_id=arena.arena_id,
        work_item_id=work_item.work_item_id,
        work_item_title=work_item.title,
        agent_name=agent_name,
        status=status,
        error=error,
        messages_generated=messages_generated,
        duration_ms=duration_ms,
        dispatched_at=start_time,
        consecutive_errors=js.consecutive_errors,
        retry_after_s=retry_after_s,
    )
    if state.store:
        await state.store.aappend_dispatch_log(record)

    return record


async def _make_record(
    state: SchedulerState,
    arena: Arena,
    work_item: WorkItem,
    agent_name: str,
    status: DispatchStatus,
    error: str,
    start_time: float,
) -> DispatchRecord:
    """Create a record for a dispatch that was skipped (no execution)."""
    record = DispatchRecord(
        arena_id=arena.arena_id,
        work_item_id=work_item.work_item_id,
        work_item_title=work_item.title,
        agent_name=agent_name,
        status=status,
        error=error,
        dispatched_at=start_time,
    )
    if state.store:
        await state.store.aappend_dispatch_log(record)
    return record


# ── Concurrent dispatch (fire-and-forget) ────────────────────────────

async def dispatch_ready_work(state: SchedulerState) -> int:
    """
    Find READY work items and spawn autonomous dispatch tasks.

    Returns the number of tasks spawned.  Tasks run independently of the
    timer loop and manage their own ``_in_progress`` lifecycle, so the
    timer loop is free to keep polling for new, potentially higher-priority
    work without waiting for the current batch to finish.

    Concurrency is bounded by checking ``_in_progress`` count against
    ``max_concurrent`` — no Semaphore/gather needed.
    """
    # Check available capacity
    available = state.config.max_concurrent - len(state._in_progress)
    if available <= 0:
        return 0

    ready_pairs = await find_ready_work(state)
    if not ready_pairs:
        return 0

    # Only spawn up to available capacity
    to_spawn = ready_pairs[:available]
    spawned = 0

    for arena_id, wid, wi in to_spawn:
        asyncio.create_task(
            _autonomous_dispatch(state, arena_id, wid, wi),
            name=f"dispatch:{wid[:8]}",
        )
        spawned += 1

    return spawned


async def _autonomous_dispatch(
    state: SchedulerState,
    arena_id: str,
    work_item_id: str,
    work_item: WorkItem,
) -> None:
    """
    Self-managed dispatch task.  Handles its own ``_in_progress``
    registration, error handling, and cleanup.  Runs independently
    of the timer loop (fire-and-forget).
    """
    # Re-check status (may have changed since find_ready_work)
    arena = state.arena_manager.get_arena(arena_id)
    if not arena:
        return
    live_item = arena.get_work_item(work_item_id)
    if not live_item or live_item.status != WorkItemStatus.READY:
        return

    # Atomically register in _in_progress
    task = asyncio.current_task()
    async with state._lock:
        if work_item_id in state._in_progress:
            return  # Already being dispatched (e.g. by ops.run)
        if task:
            state._in_progress[work_item_id] = task

    try:
        record = await dispatch_work_item(state, arena, live_item)
        if record:
            level = logging.DEBUG if record.status == DispatchStatus.OK else logging.INFO
            logger.log(level, "Autonomous dispatch %s finished: %s", work_item_id, record.status.value)
    except asyncio.CancelledError:
        logger.debug("Autonomous dispatch %s cancelled", work_item_id)
    except Exception as e:
        logger.error("Autonomous dispatch %s crashed: %s", work_item_id, e, exc_info=True)
        async with state._lock:
            state.total_errors += 1
    finally:
        async with state._lock:
            state._in_progress.pop(work_item_id, None)


# ── User schedule checker ───────────────────────────────────────────

import datetime

from cortex.scheduler.schedule import (
    MIN_REFIRE_GAP_S,
    MAX_TIMER_DELAY_S,
    compute_next_run_at,
    compute_sleep_delay,
)

async def check_user_schedules(state: SchedulerState) -> None:
    """Check and fire user-defined schedules (tasks / reminders).

    Uses schedule.compute_next_run_at() for precise, timezone-aware
    schedule evaluation.  Supports cron / at / every / simple schedule kinds.

    Called every timer cycle by timer_loop.
    """
    if not state.store:
        return

    schedules = await state.store.alist_schedules()
    if not schedules:
        return

    now = time.time()

    for s in schedules:
        if not s.enabled:
            continue

        # Compute next run if not cached or expired
        next_at = s.next_run_at
        if next_at is None or next_at <= 0:
            next_at = compute_next_run_at(s, now)
            if next_at is not None:
                s.next_run_at = next_at
                await state.store.aupdate_schedule_next_run_at(s.id, next_at)

        if next_at is None or next_at > now:
            continue

        # Anti-hot-loop: prevent double-fire within MIN_REFIRE_GAP_S
        if s.last_run_at and (now - s.last_run_at) < MIN_REFIRE_GAP_S:
            continue

        # ── Atomically claim execution ─────────────────────────────
        # Multiple workers might wake up simultaneously. We use a DB-level
        # atomic conditional update to ensure only one worker fires the task.
        claimed = await state.store.aclaim_schedule_execution(s.id, now, MIN_REFIRE_GAP_S)
        if not claimed:
            logger.debug("Schedule %s claimed by another worker, skipping", s.title)
            continue

        # ── Fire! ──────────────────────────────────────────────────
        logger.info("Firing user schedule: %s (%s, kind=%s)", s.title, s.type, s.schedule_kind)

        if s.type == "planner":
            asyncio.create_task(_run_user_schedule_task(state, s))
        elif s.type == "task" and s.prompt:
            asyncio.create_task(_run_user_schedule_task(state, s))
        else:
            # Reminder: emit event (frontend polls for events)
            state.emit_event(SchedulerEvent(
                event_type="reminder_fired",
                detail=s.title,
                work_item_id=s.id,
            ))

        # Update runs counter
        await state.store.aincrement_schedule_runs(s.id)
        s.total_runs += 1

        if s.max_runs > 0 and s.total_runs >= s.max_runs:
            await state.store.adisable_schedule(s.id)
            logger.info("Disabled schedule (reached max runs %d): %s", s.max_runs, s.title)
            continue

        # Compute and persist next run time
        if s.repeat == "once" and s.schedule_kind == "simple":
            # Disable one-shot simple schedules
            await state.store.adisable_schedule(s.id)
            logger.info("Disabled one-shot schedule: %s", s.title)
        elif s.schedule_kind == "at":
            # One-shot 'at' schedules: disable after fire
            await state.store.adisable_schedule(s.id)
            logger.info("Disabled one-shot 'at' schedule: %s", s.title)
        else:
            # Recurring: compute next run
            new_next = compute_next_run_at(s, now)
            await state.store.aupdate_schedule_next_run_at(s.id, new_next)


async def _run_user_schedule_task(state: SchedulerState, schedule) -> None:
    """Fire-and-forget execution of a scheduled task prompt.

    Actually invokes server._run_scheduled_prompt to run the LLM agent
    headlessly inside the schedule's bound cascade session.
    """
    from cortex.scheduler.state import UserSchedule
    try:
        # We emit an event so the frontend knows a task fired
        state.emit_event(SchedulerEvent(
            event_type="schedule_task_fired",
            detail=f"Running: {schedule.title}",
            work_item_id=schedule.id,
        ))
        logger.info("Scheduled task started: %s (prompt=%s...)",
                     schedule.title, schedule.prompt[:60])

        if schedule.type == "planner":
            result = await _run_proactive_planner_task(state, schedule)
        else:
            # Actually execute the prompt via the server's cascade runner
            from server import _run_scheduled_prompt
            result = await _run_scheduled_prompt(schedule)
        logger.info(
            "Scheduled task completed: %s → %s",
            schedule.title,
            str(result or "")[:80],
        )

        state.emit_event(SchedulerEvent(
            event_type="schedule_task_completed",
            detail=f"Completed: {schedule.title}",
            work_item_id=schedule.id,
        ))
    except Exception as e:
        logger.error("Failed to run scheduled task %s: %s", schedule.id, e, exc_info=True)
        state.emit_event(SchedulerEvent(
            event_type="schedule_task_error",
            detail=str(e),
            work_item_id=schedule.id,
        ))


async def _run_proactive_planner_task(state: SchedulerState, schedule) -> Any:
    if not state.run_planner_fn:
        raise RuntimeError("planner runner not configured")
    return await state.run_planner_fn(schedule)


# ── Timer loop ──────────────────────────────────────────────────────

async def timer_loop(state: SchedulerState) -> None:
    """
    Main scheduler loop.  Event-driven: computes the next wake time from
    all schedules and Arena work items, then sleeps precisely until the
    next job is due.  Falls back to MAX_TIMER_DELAY_S (60s) when idle.

    Never blocks waiting for dispatches to complete, so newly submitted
    high-priority work is always picked up within one cycle.
    """
    # state.running is already True (set in ops.start)
    state.started_at = time.time()
    logger.info(
        "Scheduler timer loop started — event-driven, max_delay=%.1fs, max_concurrent=%d, timeout=%.0fs",
        MAX_TIMER_DELAY_S,
        state.config.max_concurrent,
        state.config.job_timeout_s,
    )

    # Initial settle delay
    await asyncio.sleep(3.0)

    while state.running:
        try:
            state.total_polls += 1
            spawned = await dispatch_ready_work(state)
            if spawned:
                logger.info(
                    "Poll #%d: spawned %d tasks (in-progress: %d/%d)",
                    state.total_polls, spawned,
                    len(state._in_progress), state.config.max_concurrent,
                )
            else:
                logger.debug(
                    "Poll #%d: no work spawned (in-progress: %d/%d)",
                    state.total_polls,
                    len(state._in_progress), state.config.max_concurrent,
                )
        except asyncio.CancelledError:
            logger.info("Scheduler timer loop cancelled")
            break
        except Exception as e:
            logger.error("Scheduler poll error: %s", e, exc_info=True)
            state.total_errors += 1

        # ── Check user schedules (timed tasks / reminders) ──────────
        try:
            await check_user_schedules(state)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("User schedule check error: %s", e, exc_info=True)

        # ── Event-driven sleep: compute optimal delay ─────────────
        try:
            delay = await _compute_timer_delay(state)
            logger.debug("Timer sleeping for %.1fs", delay)
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            break

    state.running = False
    logger.info("Scheduler timer loop stopped")


async def _compute_timer_delay(state: SchedulerState) -> float:
    """Compute optimal sleep delay based on schedules and config.

    Considers:
      • User schedules (next_run_at)
      • Arena work items in backoff (next_run_at from job states)
      • MAX_TIMER_DELAY_S cap (15s drift protection)
      • MIN_REFIRE_GAP_S floor (anti-hot-loop)
      • config.poll_interval_s as upper bound when Arena work exists
    """
    now = time.time()
    earliest: float | None = None
    has_arena_work = bool(state._in_progress)

    # Check user schedules (async to avoid blocking event loop)
    if state.store:
        try:
            schedules = await state.store.alist_schedules()
            for s in schedules:
                if not s.enabled:
                    continue
                next_at = s.next_run_at
                if next_at and next_at > now:
                    if earliest is None or next_at < earliest:
                        earliest = next_at
        except (OSError, ValueError, KeyError):
            pass  # Don't let schedule query failure block the timer

        # Check Arena job states in backoff
        try:
            job_states = await state.store.aload_all_job_states()
            for js in job_states:
                if js.next_run_at and js.next_run_at > now:
                    has_arena_work = True
                    if earliest is None or js.next_run_at < earliest:
                        earliest = js.next_run_at
        except (OSError, ValueError, KeyError):
            pass

    # If there are active Arena items (in-progress or backoff), cap delay
    # at poll_interval_s to ensure timely dispatch
    max_delay = MAX_TIMER_DELAY_S
    if has_arena_work:
        max_delay = min(max_delay, state.config.poll_interval_s)

    if earliest is None:
        return max_delay

    raw_delay = earliest - now
    floored = max(raw_delay, MIN_REFIRE_GAP_S)
    return min(floored, max_delay)


# ── Watchdog ────────────────────────────────────────────────────────

async def watchdog_loop(state: SchedulerState) -> None:
    """
    Watchdog timer: periodically checks scheduler health and cancels
    stuck jobs that exceed 2× the configured timeout.
    """
    while state.running:
        try:
            await asyncio.sleep(state.config.watchdog_interval_s)
        except asyncio.CancelledError:
            break

        if not state.running:
            break

        in_progress = dict(state._in_progress)
        if not in_progress:
            continue

        logger.info(
            "Watchdog: %d jobs in progress: %s",
            len(in_progress),
            [wid[:8] for wid in in_progress],
        )

        # Check for stuck jobs and ACTUALLY cancel them
        if state.store:
            for wid, task in in_progress.items():
                js = await state.store.aload_job_state(wid)
                if js and js.running_at:
                    elapsed = time.time() - js.running_at
                    if elapsed > state.config.job_timeout_s * 2:
                        logger.warning(
                            "Watchdog: cancelling stuck job %s (%.0fs, %.1fx timeout)",
                            wid[:8], elapsed,
                            elapsed / state.config.job_timeout_s,
                        )
                        task.cancel()
                        state.emit_event(SchedulerEvent(
                            event_type="watchdog_killed",
                            work_item_id=wid,
                            detail=f"cancelled after {elapsed:.0f}s stuck",
                        ))

    logger.debug("Watchdog loop stopped")


# ── Missed job recovery ─────────────────────────────────────────────

async def recover_missed_jobs(state: SchedulerState) -> int:
    """
    On startup, detect and re-run missed jobs (sorted by urgency).

    Sorts by how overdue each job is so the most critical tasks run first,
    and staggers to prevent thundering herd.
    """
    if not state.store:
        return 0

    # Clear stale running markers AND reset Arena WorkItem status
    stale = await state.store.aload_stale_running()
    for js in stale:
        logger.warning(
            "Clearing stale running marker for %s (was running at %.0f)",
            js.work_item_id, js.running_at or 0,
        )
        await state.store.aclear_running_marker(js.work_item_id)

        # CRITICAL: Also reset the Arena WorkItem from IN_PROGRESS → READY
        # Without this, a crash during execution leaves the item permanently
        # stuck as IN_PROGRESS, invisible to find_ready_work().
        arena = state.arena_manager.get_arena(js.arena_id)
        if arena:
            wi = arena.get_work_item(js.work_item_id)
            if wi and wi.status == WorkItemStatus.IN_PROGRESS:
                arena.update_work_item(
                    js.work_item_id, status=WorkItemStatus.READY,
                )
                logger.info(
                    "Reset stale IN_PROGRESS work item %s to READY",
                    js.work_item_id,
                )

        state.emit_event(SchedulerEvent(
            event_type="stale_cleared",
            work_item_id=js.work_item_id,
            arena_id=js.arena_id,
            detail=f"stale running_at={js.running_at}",
        ))

    # Find overdue jobs (next_run_at in the past)
    now = time.time()
    all_states = await state.store.aload_all_job_states()
    overdue = [
        js for js in all_states
        if js.next_run_at and js.next_run_at < now and not js.running_at
    ]

    if not overdue:
        return 0

    # Sort by urgency: most overdue first
    overdue.sort(key=lambda js: js.next_run_at or 0)

    # Cap at max_missed_per_restart
    to_run = overdue[: state.config.max_missed_per_restart]
    deferred = overdue[state.config.max_missed_per_restart:]

    logger.info(
        "Missed job recovery: %d overdue, running %d now, deferring %d",
        len(overdue), len(to_run), len(deferred),
    )

    # Reschedule deferred jobs
    for js in deferred:
        js.next_run_at = now + state.config.poll_interval_s * 2
        await state.store.asave_job_state(js)

    # Stagger missed jobs to prevent thundering herd,
    # but let timer_loop do the actual concurrent dispatch
    count = 0
    delay_s = 0.0
    for js in to_run:
        arena = state.arena_manager.get_arena(js.arena_id)
        if not arena:
            continue
        wi = arena.get_work_item(js.work_item_id)
        if not wi or wi.status != WorkItemStatus.READY:
            continue

        state.emit_event(SchedulerEvent(
            event_type="missed_recovery",
            arena_id=js.arena_id,
            work_item_id=js.work_item_id,
            detail=f"overdue by {now - (js.next_run_at or now):.0f}s (scheduled in {delay_s:.1f}s)",
        ))

        if delay_s > 0:
            js.next_run_at = now + delay_s
            await state.store.asave_job_state(js)

        delay_s += state.config.missed_job_stagger_s
        count += 1

    return count
