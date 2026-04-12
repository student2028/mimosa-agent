"""
Scheduler — production-grade async dispatch engine for autonomous agent orchestration.

Architecture inspired by moltbot's cron service with key enhancements:
  • SQLite + WAL persistence (vs JSON files)
  • asyncio.Semaphore concurrency control (vs manual worker pool)
  • asyncio.wait_for timeout (vs Promise.race)
  • Priority-sorted missed-job recovery
  • Watchdog timer for stuck-job detection

Usage (inside server.py lifespan)::

    scheduler = Scheduler(
        arena_manager=get_arena_manager(...),
        run_turns_fn=_run_arena_turns,
        load_profiles_fn=_load_agent_profiles,
        store_path=str(ARENAS_DIR / "scheduler.db"),
    )
    await scheduler.start()
    # ... on shutdown:
    await scheduler.stop()
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from cortex.scheduler import ops
from cortex.scheduler.state import (
    DispatchRecord,
    DispatchStatus,
    JobState,
    SchedulerConfig,
    SchedulerEvent,
    SchedulerState,
)

logger = logging.getLogger(__name__)


class Scheduler:
    """
    High-level facade over the modular scheduler engine.

    Thin wrapper that delegates to ops.start/stop/status/run/dispatch_log.
    All heavy lifting happens in timer.py, store.py, and state.py.
    """

    def __init__(
        self,
        *,
        arena_manager: Any,
        run_turns_fn: Callable[..., Awaitable[list[dict]]],
        load_profiles_fn: Callable[[], list[dict[str, Any]]],
        run_planner_fn: Callable[[Any], Awaitable[Any]] | None = None,
        store_path: str = "",
        poll_interval_seconds: float = 15.0,
        max_concurrent: int = 3,
        job_timeout_seconds: float = 300.0,
        max_retries: int = 3,
    ):
        config = SchedulerConfig(
            poll_interval_s=poll_interval_seconds,
            max_concurrent=max_concurrent,
            job_timeout_s=job_timeout_seconds,
            max_retries=max_retries,
            store_path=store_path,
        )
        self.state = SchedulerState(
            arena_manager=arena_manager,
            run_turns_fn=run_turns_fn,
            load_profiles_fn=load_profiles_fn,
            run_planner_fn=run_planner_fn,
            config=config,
        )

    # ── Lifecycle ───────────────────────────────────────────────────

    async def start(self) -> None:
        """Start the scheduler (timer loop + watchdog + missed-job recovery)."""
        await ops.start(self.state)

    async def stop(self, *, timeout: float = 30.0) -> None:
        """Gracefully stop: wait for in-flight tasks, then shutdown."""
        await ops.stop(self.state, timeout=timeout)

    # ── Query ───────────────────────────────────────────────────────

    async def status(self) -> dict[str, Any]:
        """Return comprehensive scheduler status and stats."""
        return await ops.status(self.state)

    def stats(self) -> dict[str, Any]:
        """Return quick in-memory stats (synchronous)."""
        return self.state.stats()

    # ── Manual dispatch ─────────────────────────────────────────────

    async def run(self, work_item_id: str, *, mode: str = "due") -> dict[str, Any]:
        """Manually trigger a single work-item dispatch."""
        return await ops.run(self.state, work_item_id, mode=mode)

    # ── History ─────────────────────────────────────────────────────

    def dispatch_log(
        self,
        limit: int = 50,
        *,
        work_item_id: str | None = None,
        arena_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Query dispatch history from persistent store."""
        return ops.dispatch_log(
            self.state,
            limit=limit,
            work_item_id=work_item_id,
            arena_id=arena_id,
        )

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent scheduler events from in-memory ring buffer."""
        return self.state.recent_events(limit)

    # ── Properties ──────────────────────────────────────────────────

    @property
    def running(self) -> bool:
        return self.state.running

    @property
    def in_progress_count(self) -> int:
        return len(self.state._in_progress)
