"""
Scheduler state & configuration — dependency-injected core.

Implements moltbot's state.ts pattern: a single SchedulerState dataclass
holds all runtime state, and SchedulerConfig captures every tunable knob.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

# ── Type aliases ────────────────────────────────────────────────────

RunTurnsFn = Callable[..., Awaitable[list[dict]]]
LoadProfilesFn = Callable[[], list[dict[str, Any]]]
RunPlannerFn = Callable[[Any], Awaitable[Any]]


# ── Enums ───────────────────────────────────────────────────────────

class DispatchStatus(str, Enum):
    OK = "ok"
    ERROR = "error"
    TIMEOUT = "timeout"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


# ── Config ──────────────────────────────────────────────────────────

@dataclass
class SchedulerConfig:
    """All tunable scheduler parameters with sane defaults."""
    poll_interval_s: float = 15.0
    max_concurrent: int = 3
    job_timeout_s: float = 300.0
    max_retries: int = 3
    backoff_schedule: list[float] = field(
        default_factory=lambda: [30, 60, 300, 900, 3600],
    )
    missed_job_stagger_s: float = 5.0
    max_missed_per_restart: int = 5
    watchdog_interval_s: float = 60.0
    min_refire_gap_s: float = 2.0   # Anti-hot-loop: min gap between consecutive fires
    store_path: str = ""  # SQLite DB path — set by caller


# ── Dispatch Record ────────────────────────────────────────────────

@dataclass
class DispatchRecord:
    """Immutable audit record of a single work-item dispatch."""
    arena_id: str
    work_item_id: str
    work_item_title: str
    agent_name: str = ""
    status: DispatchStatus = DispatchStatus.OK
    error: str = ""
    messages_generated: int = 0
    duration_ms: float = 0.0
    dispatched_at: float = field(default_factory=time.time)
    consecutive_errors: int = 0
    retry_after_s: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "arena_id": self.arena_id,
            "work_item_id": self.work_item_id,
            "work_item_title": self.work_item_title,
            "agent_name": self.agent_name,
            "status": self.status.value,
            "error": self.error,
            "messages_generated": self.messages_generated,
            "duration_ms": round(self.duration_ms, 2),
            "dispatched_at": self.dispatched_at,
            "consecutive_errors": self.consecutive_errors,
            "retry_after_s": self.retry_after_s,
        }


# ── Job State (per work-item scheduling metadata) ──────────────────

@dataclass
class JobState:
    """Per-work-item scheduling metadata persisted across restarts."""
    work_item_id: str
    arena_id: str
    last_run_at: float | None = None
    next_run_at: float | None = None
    running_at: float | None = None
    last_status: str = ""
    last_error: str = ""
    last_duration_ms: float = 0.0
    consecutive_errors: int = 0
    total_runs: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "work_item_id": self.work_item_id,
            "arena_id": self.arena_id,
            "last_run_at": self.last_run_at,
            "next_run_at": self.next_run_at,
            "running_at": self.running_at,
            "last_status": self.last_status,
            "last_error": self.last_error,
            "last_duration_ms": round(self.last_duration_ms, 2),
            "consecutive_errors": self.consecutive_errors,
            "total_runs": self.total_runs,
        }


# ── User Schedule (user-created timed plan) ────────────────────────

@dataclass
class UserSchedule:
    """A user-defined scheduled task or reminder.

    Unlike WorkItem (which lives inside an Arena), UserSchedule is a
    top-level concept: the user sets a time + repeat pattern, and the
    server executes it autonomously.

    Supports four schedule kinds:
      • "simple" — legacy HH:MM + repeat (daily/weekdays/weekly/once)
      • "cron"   — standard cron expression (5/6 fields) with timezone
      • "at"     — one-shot absolute timestamp (epoch seconds)
      • "every"  — fixed interval (seconds)
    """
    id: str
    type: str = "task"           # "task" | "reminder"
    title: str = ""
    prompt: str = ""             # AI prompt (task type only)
    # Legacy fields (schedule_kind="simple")
    time: str = "09:00"          # HH:MM
    date: str = ""               # YYYY-MM-DD (optional, for once)
    repeat: str = "daily"        # once | daily | weekdays | weekly
    # New schedule fields
    schedule_kind: str = "simple"  # simple | cron | at | every
    cron_expr: str = ""          # Cron expression, e.g. "0 7 * * *"
    timezone: str = ""           # IANA timezone, e.g. "Asia/Shanghai"
    interval_s: float = 0        # Interval in seconds (every mode)
    run_at: float = 0            # Epoch timestamp (at mode)
    next_run_at: float | None = None  # Cached next fire time (for event-driven timer)
    enabled: bool = True
    notify_feishu: bool = False
    last_run_at: float | None = None
    cascade_id: str = ""
    max_runs: int = 0
    total_runs: int = 0
    source: str = "manual"      # manual | planner | system
    category: str = ""          # reminder | followup | action | planner
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=lambda: __import__('time').time())
    updated_at: float = field(default_factory=lambda: __import__('time').time())

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "title": self.title,
            "prompt": self.prompt,
            "time": self.time,
            "date": self.date,
            "repeat": self.repeat,
            "schedule_kind": self.schedule_kind,
            "cron_expr": self.cron_expr,
            "timezone": self.timezone,
            "interval_s": self.interval_s,
            "run_at": self.run_at,
            "next_run_at": self.next_run_at,
            "enabled": self.enabled,
            "notify_feishu": self.notify_feishu,
            "last_run_at": self.last_run_at,
            "cascade_id": self.cascade_id,
            "max_runs": self.max_runs,
            "total_runs": self.total_runs,
            "source": self.source,
            "category": self.category,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


# ── Event ───────────────────────────────────────────────────────────

@dataclass
class SchedulerEvent:
    """Lightweight scheduler lifecycle event."""
    event_type: str  # started | stopped | dispatched | failed | timeout | recovered
    arena_id: str = ""
    work_item_id: str = ""
    agent_name: str = ""
    detail: str = ""
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "arena_id": self.arena_id,
            "work_item_id": self.work_item_id,
            "agent_name": self.agent_name,
            "detail": self.detail,
            "timestamp": self.timestamp,
        }


# ── Scheduler State ────────────────────────────────────────────────

class SchedulerState:
    """
    Mutable runtime state container for the scheduler.

    All modules (timer, ops, store) operate on a shared SchedulerState
    instance. The asyncio.Lock serialises mutations that touch persistence
    or the in-progress map.
    """

    def __init__(
        self,
        *,
        arena_manager: Any,
        run_turns_fn: RunTurnsFn,
        load_profiles_fn: LoadProfilesFn,
        run_planner_fn: RunPlannerFn | None = None,
        config: SchedulerConfig | None = None,
    ):
        from cortex.arena import ArenaManager
        self.arena_manager: ArenaManager = arena_manager
        self.run_turns_fn = run_turns_fn
        self.load_profiles_fn = load_profiles_fn
        self.run_planner_fn = run_planner_fn
        self.config = config or SchedulerConfig()

        # Runtime state
        self.running = False
        self.timer_task: asyncio.Task | None = None
        self.watchdog_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(self.config.max_concurrent)
        self._in_progress: dict[str, asyncio.Task] = {}  # work_item_id → task

        # Stats
        self.total_polls: int = 0
        self.total_dispatched: int = 0
        self.total_errors: int = 0
        self.started_at: float | None = None

        # In-memory event log (bounded ring buffer — O(1) append + auto-evict)
        self._events: deque[SchedulerEvent] = deque(maxlen=200)

        # Store handle — set during start()
        self.store: Any = None  # SchedulerStore — avoids circular import

    def emit_event(self, event: SchedulerEvent) -> None:
        self._events.append(event)  # deque auto-evicts oldest when full
        logger.info(
            "scheduler.event: %s arena=%s work=%s %s",
            event.event_type,
            event.arena_id[:8] if event.arena_id else "-",
            event.work_item_id[:8] if event.work_item_id else "-",
            event.detail,
        )

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        events = list(self._events)
        return [e.to_dict() for e in events[-limit:]]

    def stats(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "started_at": self.started_at,
            "total_polls": self.total_polls,
            "total_dispatched": self.total_dispatched,
            "total_errors": self.total_errors,
            "in_progress_count": len(self._in_progress),
            "in_progress_items": list(self._in_progress.keys()),
            "config": {
                "poll_interval_s": self.config.poll_interval_s,
                "max_concurrent": self.config.max_concurrent,
                "job_timeout_s": self.config.job_timeout_s,
                "max_retries": self.config.max_retries,
            },
        }
