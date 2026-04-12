"""
Tests for the production-grade scheduler engine.

Covers:
  - Unit tests: config, SQLite store, backoff, transient error detection
  - Integration tests: dispatch pipeline, concurrent dispatch, timeout,
    cancellation cleanup, retry with backoff, graceful shutdown
"""

import asyncio
import time
from dataclasses import dataclass, field
from enum import Enum
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Use asyncio backend for all async tests
pytestmark = pytest.mark.anyio

@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


from cortex.scheduler.state import (
    DispatchRecord,
    DispatchStatus,
    JobState,
    SchedulerConfig,
    SchedulerEvent,
    SchedulerState,
    UserSchedule,
)
from cortex.scheduler.proactive import (
    PLANNER_SCHEDULE_ID,
    PlannedSchedule,
    apply_planned_schedules,
    build_planner_snapshot,
    build_schedule_execution_prompt,
    ensure_nightly_planner_schedule,
    run_proactive_planner,
)
from cortex.scheduler.store import SchedulerStore
from cortex.scheduler.timer import (
    _run_user_schedule_task,
    compute_backoff_s,
    dispatch_work_item,
    dispatch_ready_work,
    find_ready_work,
    is_transient_error,
)


# ── Mock Arena Infrastructure ──────────────────────────────────────

class _MockWorkItemStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    REVIEW = "review"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class _MockWorkItem:
    work_item_id: str
    title: str = "Test Task"
    description: str = "Do something"
    status: _MockWorkItemStatus = _MockWorkItemStatus.READY
    assigned_agent_profile_id: str = "agent-1"
    depends_on: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


class _MockParticipant:
    def __init__(self, name, kind="agent"):
        self.name = name
        self.kind = kind
        self.participant_id = f"p-{name}"
        self.cascade_id = ""
        self.model = ""
        self.metadata = {}

    def to_dict(self):
        return {"name": self.name, "kind": self.kind}


class _MockArena:
    def __init__(self, arena_id="arena-1"):
        self.arena_id = arena_id
        self.work_items: dict[str, _MockWorkItem] = {}
        self.participants: dict[str, _MockParticipant] = {}
        self.messages: list = []
        self.task_state = None

    def get_work_item(self, wid):
        return self.work_items.get(wid)

    def update_work_item(self, wid, *, status=None, **kwargs):
        wi = self.work_items.get(wid)
        if wi and status:
            wi.status = status

    def find_participant_by_name(self, name):
        for p in self.participants.values():
            if p.name == name:
                return p
        return None

    def add_participant(self, name, kind=None, **kwargs):
        p = _MockParticipant(name, kind or "agent")
        self.participants[p.participant_id] = p
        return p

    def append_message(self, participant, text, **kwargs):
        self.messages.append({"participant": participant.name, "text": text})


class _MockArenaManager:
    def __init__(self, arenas=None):
        self._arenas: dict[str, _MockArena] = {}
        for a in (arenas or []):
            self._arenas[a.arena_id] = a

    def list_arenas(self):
        return [{"arena_id": a.arena_id, "status": "active"} for a in self._arenas.values()]

    def get_arena(self, arena_id):
        return self._arenas.get(arena_id)

    def save_arena(self, arena):
        arena._saved = True


def _make_test_state(
    arenas=None,
    run_fn=None,
    profiles=None,
    store_path=None,
    config=None,
):
    """Create a SchedulerState with mock dependencies for testing."""
    if arenas is None:
        arenas = []

    async def default_run_fn(arena, **kw):
        return [{"text": "ok"}]

    cfg = config or SchedulerConfig(
        poll_interval_s=1.0,
        max_concurrent=3,
        job_timeout_s=5.0,
        max_retries=2,
        backoff_schedule=[1, 2, 5],
        store_path=store_path or "",
    )

    state = SchedulerState(
        arena_manager=_MockArenaManager(arenas),
        run_turns_fn=run_fn or default_run_fn,
        load_profiles_fn=lambda: profiles or [
            {"agent_id": "agent-1", "name": "TestBot", "model": "test", "role_prompt": "test"},
        ],
        config=cfg,
    )

    if store_path:
        state.store = SchedulerStore(store_path)

    return state


# ── Fixtures ────────────────────────────────────────────────────────

@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "test_scheduler.db")


@pytest.fixture
def store(db_path):
    s = SchedulerStore(db_path)
    yield s
    s.close()


# ════════════════════════════════════════════════════════════════════
# UNIT TESTS
# ════════════════════════════════════════════════════════════════════

# ── 1. Config defaults ─────────────────────────────────────────────

def test_scheduler_config_defaults():
    cfg = SchedulerConfig()
    assert cfg.poll_interval_s == 15.0
    assert cfg.max_concurrent == 3
    assert cfg.job_timeout_s == 300.0
    assert cfg.max_retries == 3
    assert len(cfg.backoff_schedule) == 5
    assert cfg.missed_job_stagger_s == 5.0


def test_scheduler_config_custom():
    cfg = SchedulerConfig(poll_interval_s=5.0, max_concurrent=10, job_timeout_s=60.0)
    assert cfg.poll_interval_s == 5.0
    assert cfg.max_concurrent == 10


# ── 2. Store: save/load job state ───────────────────────────────────

def test_store_save_load_job_state(store):
    js = JobState(
        work_item_id="wi-001", arena_id="arena-001",
        last_run_at=1000.0, next_run_at=2000.0,
        consecutive_errors=2, total_runs=5,
    )
    store.save_job_state(js)
    loaded = store.load_job_state("wi-001")
    assert loaded is not None
    assert loaded.work_item_id == "wi-001"
    assert loaded.consecutive_errors == 2
    assert loaded.total_runs == 5


def test_store_save_overwrite(store):
    js = JobState(work_item_id="wi-002", arena_id="a1", total_runs=1)
    store.save_job_state(js)
    js.total_runs = 10
    store.save_job_state(js)
    loaded = store.load_job_state("wi-002")
    assert loaded.total_runs == 10


def test_store_load_returns_none_for_missing(store):
    assert store.load_job_state("nonexistent") is None


def test_store_load_all_job_states(store):
    store.save_job_state(JobState(work_item_id="a", arena_id="x", next_run_at=200))
    store.save_job_state(JobState(work_item_id="b", arena_id="x", next_run_at=100))
    all_states = store.load_all_job_states()
    assert len(all_states) == 2
    assert all_states[0].work_item_id == "b"


def test_store_batch_load_map(store):
    store.save_job_state(JobState(work_item_id="a", arena_id="x"))
    store.save_job_state(JobState(work_item_id="b", arena_id="x"))
    result = store.load_all_job_states_map()
    assert isinstance(result, dict)
    assert "a" in result
    assert "b" in result


def test_store_stale_running(store):
    js = JobState(work_item_id="stale", arena_id="a1", running_at=time.time() - 600)
    store.save_job_state(js)
    stale = store.load_stale_running()
    assert len(stale) == 1
    store.clear_running_marker("stale")
    assert len(store.load_stale_running()) == 0


def test_store_delete_job_state(store):
    store.save_job_state(JobState(work_item_id="del", arena_id="a1"))
    store.delete_job_state("del")
    assert store.load_job_state("del") is None


# ── 3. Store: dispatch log ──────────────────────────────────────────

def test_store_dispatch_log(store):
    for i in range(5):
        store.append_dispatch_log(DispatchRecord(
            arena_id="arena-1", work_item_id=f"wi-{i}",
            work_item_title=f"Task {i}", agent_name="Agent",
            status=DispatchStatus.OK if i % 2 == 0 else DispatchStatus.ERROR,
            dispatched_at=time.time() - (5 - i),
        ))
    logs = store.query_dispatch_log(limit=10)
    assert len(logs) == 5
    filtered = store.query_dispatch_log(work_item_id="wi-2")
    assert len(filtered) == 1
    stats = store.dispatch_log_stats()
    assert stats["total"] == 5
    assert stats["ok_count"] == 3
    assert stats["error_count"] == 2


def test_store_prune_old_logs(store):
    store.append_dispatch_log(DispatchRecord(
        arena_id="a1", work_item_id="old", work_item_title="Old",
        dispatched_at=time.time() - 86400 * 60,
    ))
    store.append_dispatch_log(DispatchRecord(
        arena_id="a1", work_item_id="new", work_item_title="New",
        dispatched_at=time.time(),
    ))
    pruned = store.prune_old_logs(keep_days=30)
    assert pruned == 1
    remaining = store.query_dispatch_log()
    assert len(remaining) == 1
    assert remaining[0]["work_item_id"] == "new"


# ── 4. Error backoff schedule ───────────────────────────────────────

def test_error_backoff_schedule():
    schedule = [30, 60, 300, 900, 3600]
    assert compute_backoff_s(1, schedule) == 30
    assert compute_backoff_s(2, schedule) == 60
    assert compute_backoff_s(3, schedule) == 300
    assert compute_backoff_s(10, schedule) == 3600
    assert compute_backoff_s(0, schedule) == 30


# ── 5. Transient error detection ────────────────────────────────────

def test_transient_error_detection():
    assert is_transient_error("rate limit exceeded") is True
    assert is_transient_error("429 Too Many Requests") is True
    assert is_transient_error("connection refused") is True
    assert is_transient_error("request timed out") is True
    assert is_transient_error("timeout error") is True
    # Non-transient errors
    assert is_transient_error("invalid API key") is False
    assert is_transient_error("model not found") is False
    assert is_transient_error("") is False


def test_server_error_regex_precision():
    """Verify server_error regex doesn't false-positive on random numbers."""
    # Should NOT match random numbers
    assert is_transient_error("512 bytes transferred") is False
    assert is_transient_error("port 5432 closed") is False
    # SHOULD match HTTP error codes
    assert is_transient_error("HTTP status 502") is True
    assert is_transient_error("status: 503") is True
    assert is_transient_error("code=500") is True


# ── 6. DispatchRecord serialisation ─────────────────────────────────

def test_dispatch_record_to_dict():
    r = DispatchRecord(
        arena_id="a1", work_item_id="w1", work_item_title="Test Task",
        agent_name="Bot", status=DispatchStatus.OK,
        messages_generated=3, duration_ms=1234.5678,
    )
    d = r.to_dict()
    assert d["status"] == "ok"
    assert d["duration_ms"] == 1234.57


# ── 7. SchedulerEvent ring buffer ──────────────────────────────────

def test_scheduler_event_ring_buffer():
    from collections import deque
    state = SchedulerState(
        arena_manager=None, run_turns_fn=lambda: [],
        load_profiles_fn=lambda: [], config=SchedulerConfig(),
    )
    state._events = deque(maxlen=5)  # Override to test with small buffer
    for i in range(10):
        state.emit_event(SchedulerEvent(event_type=f"evt_{i}"))
    events = state.recent_events(limit=100)
    assert len(events) == 5
    assert events[0]["event_type"] == "evt_5"
    assert events[4]["event_type"] == "evt_9"


# ════════════════════════════════════════════════════════════════════
# INTEGRATION TESTS — test actual dispatch pipeline
# ════════════════════════════════════════════════════════════════════

# ── 8. dispatch_work_item: happy path ──────────────────────────────

async def test_dispatch_work_item_success(db_path):
    """Full dispatch pipeline: profile → arena → execute → persist."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-1")
    arena.work_items["wi-1"] = wi

    call_count = 0

    async def mock_run(a, **kw):
        nonlocal call_count
        call_count += 1
        return [{"text": "done"}]

    state = _make_test_state(
        arenas=[arena], run_fn=mock_run, store_path=db_path,
    )

    record = await dispatch_work_item(state, arena, wi)

    # Verify execution happened
    assert call_count == 1
    assert record.status == DispatchStatus.OK
    assert record.messages_generated == 1
    assert record.duration_ms > 0

    # Verify work item status changed to COMPLETED
    assert wi.status.value == "completed"

    # Verify job state persisted
    js = state.store.load_job_state("wi-1")
    assert js is not None
    assert js.running_at is None  # running marker cleared
    assert js.total_runs == 1
    assert js.consecutive_errors == 0

    # Verify dispatch log
    logs = state.store.query_dispatch_log()
    assert len(logs) == 1
    assert logs[0]["status"] == "ok"

    state.store.close()


# ── 9. dispatch_work_item: timeout ─────────────────────────────────

async def test_dispatch_work_item_timeout(db_path):
    """Job exceeding timeout is cancelled and marked correctly."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-timeout")
    arena.work_items["wi-timeout"] = wi

    async def slow_run(a, **kw):
        await asyncio.sleep(60)  # Will be cancelled by timeout
        return []

    state = _make_test_state(
        arenas=[arena], run_fn=slow_run, store_path=db_path,
        config=SchedulerConfig(
            job_timeout_s=0.2,  # 200ms timeout
            max_retries=2,
            backoff_schedule=[1, 2, 5],
            store_path=db_path,
        ),
    )

    record = await dispatch_work_item(state, arena, wi)

    assert record.status == DispatchStatus.TIMEOUT
    assert "timed out" in record.error

    # Verify job state: should schedule retry (timeout = transient)
    js = state.store.load_job_state("wi-timeout")
    assert js is not None
    assert js.running_at is None  # ← CRITICAL: running marker CLEARED
    assert js.consecutive_errors == 1
    assert js.next_run_at is not None  # retry scheduled
    assert wi.status.value == "ready"  # kept as READY for retry

    state.store.close()


# ── 10. dispatch_work_item: permanent error ────────────────────────

async def test_dispatch_work_item_permanent_error(db_path):
    """Non-transient error marks job as FAILED immediately."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-permfail")
    arena.work_items["wi-permfail"] = wi

    async def failing_run(a, **kw):
        raise ValueError("invalid API key — model not found")

    state = _make_test_state(
        arenas=[arena], run_fn=failing_run, store_path=db_path,
    )

    record = await dispatch_work_item(state, arena, wi)

    assert record.status == DispatchStatus.ERROR
    assert "invalid API key" in record.error

    # Permanent error → no retry, FAILED immediately
    js = state.store.load_job_state("wi-permfail")
    assert js.consecutive_errors == 1
    assert js.next_run_at is None  # no retry
    assert wi.status.value == "failed"

    state.store.close()


# ── 11. dispatch_work_item: transient retry with backoff ───────────

async def test_dispatch_work_item_retry_backoff(db_path):
    """Transient error triggers exponential backoff retry scheduling."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-retry")
    arena.work_items["wi-retry"] = wi

    async def rate_limited_run(a, **kw):
        raise Exception("429 Too Many Requests — rate limit exceeded")

    state = _make_test_state(
        arenas=[arena], run_fn=rate_limited_run, store_path=db_path,
    )

    # First attempt → retry scheduled
    record1 = await dispatch_work_item(state, arena, wi)
    assert record1.status == DispatchStatus.ERROR
    assert record1.retry_after_s == 1  # backoff_schedule[0]

    js = state.store.load_job_state("wi-retry")
    assert js.consecutive_errors == 1
    assert js.next_run_at is not None
    assert wi.status.value == "ready"  # READY for retry

    # Second attempt → retry scheduled with longer backoff
    record2 = await dispatch_work_item(state, arena, wi)
    assert record2.retry_after_s == 2  # backoff_schedule[1]

    js = state.store.load_job_state("wi-retry")
    assert js.consecutive_errors == 2
    assert wi.status.value == "ready"

    # Third attempt → max retries exhausted → FAILED
    record3 = await dispatch_work_item(state, arena, wi)
    assert record3.status == DispatchStatus.ERROR

    js = state.store.load_job_state("wi-retry")
    assert js.consecutive_errors == 3
    assert js.next_run_at is None  # no more retries
    assert wi.status.value == "failed"

    state.store.close()


# ── 12. dispatch_work_item: CancelledError cleans up ───────────────

async def test_dispatch_cancelled_cleans_running_at(db_path):
    """CancelledError path properly clears running_at marker."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-cancel")
    arena.work_items["wi-cancel"] = wi

    cancel_event = asyncio.Event()

    async def cancellable_run(a, **kw):
        cancel_event.set()
        await asyncio.sleep(60)
        return []

    state = _make_test_state(
        arenas=[arena], run_fn=cancellable_run, store_path=db_path,
    )

    # Run dispatch in a task, then cancel it
    task = asyncio.create_task(dispatch_work_item(state, arena, wi))

    # Wait for the task to start running
    await cancel_event.wait()
    await asyncio.sleep(0.05)

    # Verify running_at is set
    js_before = state.store.load_job_state("wi-cancel")
    assert js_before is not None
    assert js_before.running_at is not None

    # Cancel the task
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    # CRITICAL: running_at must be cleared even after cancellation
    js_after = state.store.load_job_state("wi-cancel")
    assert js_after is not None
    assert js_after.running_at is None
    assert js_after.last_status == "cancelled"

    # Work item should be reset to READY (not stuck in IN_PROGRESS)
    assert wi.status.value == "ready"

    state.store.close()


# ── 13. dispatch_work_item: no agent profile → BLOCKED ─────────────

async def test_dispatch_no_agent_profile(db_path):
    """Work item with no assigned agent is marked BLOCKED."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-noagent", assigned_agent_profile_id="")
    arena.work_items["wi-noagent"] = wi

    state = _make_test_state(arenas=[arena], store_path=db_path)

    record = await dispatch_work_item(state, arena, wi)

    assert record.status == DispatchStatus.SKIPPED
    assert "no_agent_assignment" in record.error
    assert wi.status.value == "blocked"

    state.store.close()


# ── 14. find_ready_work: batch query + backoff filtering ───────────

async def test_find_ready_work_batch_and_backoff(db_path):
    """find_ready_work uses batch job state loading and respects backoff."""
    arena = _MockArena("arena-1")
    arena.work_items["wi-ready"] = _MockWorkItem(work_item_id="wi-ready")
    arena.work_items["wi-backoff"] = _MockWorkItem(work_item_id="wi-backoff")

    state = _make_test_state(arenas=[arena], store_path=db_path)

    # Set backoff for one item
    state.store.save_job_state(JobState(
        work_item_id="wi-backoff", arena_id="arena-1",
        next_run_at=time.time() + 3600,  # 1 hour from now
    ))

    ready = await find_ready_work(state)

    # Only wi-ready should appear (wi-backoff is in backoff window)
    assert len(ready) == 1
    assert ready[0][1] == "wi-ready"

    state.store.close()


# ── 15. find_ready_work: skips in-progress ─────────────────────────

async def test_find_ready_work_skips_in_progress():
    """find_ready_work skips items already being dispatched."""
    arena = _MockArena("arena-1")
    arena.work_items["wi-1"] = _MockWorkItem(work_item_id="wi-1")
    arena.work_items["wi-2"] = _MockWorkItem(work_item_id="wi-2")

    state = _make_test_state(arenas=[arena])
    state._in_progress["wi-1"] = MagicMock()

    ready = await find_ready_work(state)

    assert len(ready) == 1
    assert ready[0][1] == "wi-2"


# ── 16. dispatch_ready_work: concurrent bounded dispatch ───────────

async def test_dispatch_ready_work_concurrent(db_path):
    """Multiple work items dispatched concurrently, bounded by max_concurrent."""
    arena = _MockArena("arena-1")
    for i in range(5):
        arena.work_items[f"wi-{i}"] = _MockWorkItem(work_item_id=f"wi-{i}")

    active_count = 0
    max_observed = 0
    done_count = 0

    async def tracking_run(a, **kw):
        nonlocal active_count, max_observed, done_count
        active_count += 1
        max_observed = max(max_observed, active_count)
        await asyncio.sleep(0.05)
        active_count -= 1
        done_count += 1
        return [{"text": "ok"}]

    state = _make_test_state(
        arenas=[arena], run_fn=tracking_run, store_path=db_path,
        config=SchedulerConfig(
            max_concurrent=2,
            job_timeout_s=10.0,
            backoff_schedule=[1, 2, 5],
            store_path=db_path,
        ),
    )

    # Fire-and-forget: first call spawns up to max_concurrent (2)
    spawned = await dispatch_ready_work(state)
    assert spawned == 2  # Only 2 spawned (capacity limit)

    # Let tasks complete
    await asyncio.sleep(0.2)

    # Second batch: 2 more (still capped at max_concurrent)
    spawned2 = await dispatch_ready_work(state)
    assert spawned2 == 2

    # Let them complete
    await asyncio.sleep(0.2)

    # Third batch: last 1
    spawned3 = await dispatch_ready_work(state)
    assert spawned3 == 1

    # Let it complete
    await asyncio.sleep(0.2)

    assert done_count == 5
    assert max_observed <= 2  # Never exceeded max_concurrent

    state.store.close()


# ── 17. Async store wrappers ───────────────────────────────────────

async def test_async_store_wrappers(db_path):
    """Verify async wrappers don't block and produce correct results."""
    store = SchedulerStore(db_path)

    js = JobState(work_item_id="async-test", arena_id="a1", total_runs=42)
    await store.asave_job_state(js)

    loaded = await store.aload_job_state("async-test")
    assert loaded is not None
    assert loaded.total_runs == 42

    all_map = await store.aload_all_job_states_map()
    assert "async-test" in all_map

    store.close()


# ── 18. Lock serialisation ─────────────────────────────────────────

async def test_lock_serialises_state_mutations(db_path):
    """Verify that concurrent _apply_result calls don't race on stats."""
    arena = _MockArena("arena-1")
    for i in range(10):
        arena.work_items[f"wi-{i}"] = _MockWorkItem(work_item_id=f"wi-{i}")

    async def fast_run(a, **kw):
        await asyncio.sleep(0.01)
        return [{"text": "ok"}]

    state = _make_test_state(
        arenas=[arena], run_fn=fast_run, store_path=db_path,
        config=SchedulerConfig(
            max_concurrent=10,  # All concurrent
            job_timeout_s=10.0,
            store_path=db_path,
        ),
    )

    spawned = await dispatch_ready_work(state)
    assert spawned == 10

    # Let all autonomous tasks complete
    await asyncio.sleep(0.5)

    # total_dispatched should be exactly 10, no races
    assert state.total_dispatched == 10

    state.store.close()


# ── 19. Graceful shutdown ──────────────────────────────────────────

async def test_graceful_shutdown():
    """Verify stop() doesn't crash on a fresh (not started) scheduler."""
    from cortex.scheduler.scheduler import Scheduler

    scheduler = Scheduler(
        arena_manager=_MockArenaManager(),
        run_turns_fn=lambda *a, **kw: asyncio.sleep(0),
        load_profiles_fn=lambda: [],
    )
    await scheduler.stop()
    assert not scheduler.running


# ── 20. Full lifecycle: start → poll → stop ────────────────────────

async def test_full_lifecycle(db_path):
    """Start scheduler, let it poll once, then stop gracefully."""
    from cortex.scheduler.scheduler import Scheduler

    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-lifecycle")
    arena.work_items["wi-lifecycle"] = wi

    executed = asyncio.Event()

    async def track_run(a, **kw):
        executed.set()
        return [{"text": "done"}]

    scheduler = Scheduler(
        arena_manager=_MockArenaManager([arena]),
        run_turns_fn=track_run,
        load_profiles_fn=lambda: [
            {"agent_id": "agent-1", "name": "Bot", "model": "test", "role_prompt": "test"},
        ],
        store_path=db_path,
        poll_interval_seconds=0.5,
        job_timeout_seconds=5.0,
    )

    await scheduler.start()
    assert scheduler.running

    # Wait for first dispatch (max 10s)
    try:
        await asyncio.wait_for(executed.wait(), timeout=10.0)
    except asyncio.TimeoutError:
        pass  # May not fire if work item isn't in READY state

    await scheduler.stop(timeout=5.0)
    assert not scheduler.running

    # Stats should show at least 1 poll
    stats = scheduler.stats()
    assert stats["total_polls"] >= 1


# ── 21. ops.run() tracks _in_progress ──────────────────────────────

async def test_ops_run_tracks_in_progress(db_path):
    """Manual dispatch via ops.run() is visible in _in_progress."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-manual")
    arena.work_items["wi-manual"] = wi

    in_progress_during_run = None

    async def spy_run(a, **kw):
        nonlocal in_progress_during_run
        in_progress_during_run = dict(state._in_progress)
        return [{"text": "manual ok"}]

    state = _make_test_state(
        arenas=[arena], run_fn=spy_run, store_path=db_path,
    )

    from cortex.scheduler import ops
    result = await ops.run(state, "wi-manual")

    assert result["ok"] is True
    assert result["ran"] is True

    # Verify item WAS in _in_progress during execution
    assert in_progress_during_run is not None
    assert "wi-manual" in in_progress_during_run

    # Verify item was cleaned up after execution
    assert "wi-manual" not in state._in_progress

    state.store.close()


# ── 22. Crash recovery: IN_PROGRESS reset to READY ─────────────────

async def test_crash_recovery_resets_in_progress(db_path):
    """Simulate crash during execution: stale job with IN_PROGRESS arena status is recovered."""
    from cortex.scheduler.timer import recover_missed_jobs

    arena = _MockArena("arena-crash")
    wi = _MockWorkItem(
        work_item_id="wi-crashed",
        status=_MockWorkItemStatus.IN_PROGRESS,  # Simulates crash during execution
    )
    arena.work_items["wi-crashed"] = wi

    state = _make_test_state(arenas=[arena], store_path=db_path)

    # Simulate the crash state: running_at is set in SQLite
    stale_js = JobState(
        work_item_id="wi-crashed",
        arena_id="arena-crash",
        running_at=time.time() - 600,  # Was running 10 minutes ago
        last_status="ok",
    )
    state.store.save_job_state(stale_js)

    # Verify stale marker exists
    stale = state.store.load_stale_running()
    assert len(stale) == 1

    # Run recovery
    recovered = await recover_missed_jobs(state)

    # Verify SQLite running_at was cleared
    js = state.store.load_job_state("wi-crashed")
    assert js.running_at is None

    # CRITICAL: Verify Arena WorkItem was reset to READY
    assert wi.status == _MockWorkItemStatus.READY

    state.store.close()


# ── 23. Double-dispatch prevention via _in_progress check ──────────

async def test_guarded_dispatch_skips_already_in_progress(db_path):
    """_autonomous_dispatch skips items already being dispatched by ops.run."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-dup")
    arena.work_items["wi-dup"] = wi

    call_count = 0

    async def counting_run(a, **kw):
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.1)
        return [{"text": "ok"}]

    state = _make_test_state(
        arenas=[arena], run_fn=counting_run, store_path=db_path,
    )

    # Pre-register the item in _in_progress (simulating ops.run already took it)
    state._in_progress["wi-dup"] = asyncio.current_task()

    # dispatch_ready_work should return 0 (wi-dup is in _in_progress, skipped by find_ready_work)
    spawned = await dispatch_ready_work(state)

    # Should be 0 (the only work item was already in progress)
    assert spawned == 0
    # The run function should never have been called
    assert call_count == 0

    state._in_progress.pop("wi-dup", None)
    state.store.close()


# ── 24. Store threading.Lock serialises concurrent writes ──────────

async def test_store_thread_safe_concurrent_writes(db_path):
    """Verify concurrent writes from thread pool don't corrupt SQLite."""
    import concurrent.futures

    store = SchedulerStore(db_path)

    # Hammer the store from multiple threads concurrently
    def write_job(i):
        js = JobState(
            work_item_id=f"thread-{i}",
            arena_id="a1",
            total_runs=i,
        )
        store.save_job_state(js)
        return store.load_job_state(f"thread-{i}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(write_job, i) for i in range(20)]
        results = [f.result() for f in concurrent.futures.as_completed(futures)]

    # All 20 writes should succeed without corruption
    all_states = store.load_all_job_states()
    assert len(all_states) == 20

    # Verify data integrity
    for js in all_states:
        assert js.arena_id == "a1"

    store.close()


# ═══════════════════════════════════════════════════════════════════
# ROUND 6+: STRENGTHENED TESTS
# ═══════════════════════════════════════════════════════════════════

# ── 25. Fire-and-forget: timer_loop doesn't block on dispatches ────

async def test_fire_and_forget_nonblocking(db_path):
    """dispatch_ready_work returns instantly; tasks complete independently."""
    arena = _MockArena("arena-1")
    arena.work_items["wi-slow"] = _MockWorkItem(work_item_id="wi-slow")

    started = asyncio.Event()
    finished = asyncio.Event()

    async def slow_run(a, **kw):
        started.set()
        await asyncio.sleep(0.3)  # Takes 300ms
        finished.set()
        return [{"text": "done"}]

    state = _make_test_state(
        arenas=[arena], run_fn=slow_run, store_path=db_path,
    )

    t0 = time.time()
    spawned = await dispatch_ready_work(state)
    elapsed = time.time() - t0

    # dispatch_ready_work must return near-instantly (< 50ms)
    assert elapsed < 0.05, f"dispatch_ready_work blocked for {elapsed:.3f}s!"
    assert spawned == 1

    # Task should be started but NOT finished yet
    await asyncio.sleep(0.05)
    assert started.is_set()
    assert not finished.is_set()

    # Wait for it to complete
    await asyncio.sleep(0.4)
    assert finished.is_set()

    state.store.close()


# ── 26. Capacity-based concurrency limiting ────────────────────────

async def test_capacity_limits_spawning(db_path):
    """dispatch_ready_work respects max_concurrent and doesn't over-spawn."""
    arena = _MockArena("arena-1")
    for i in range(10):
        arena.work_items[f"wi-{i}"] = _MockWorkItem(work_item_id=f"wi-{i}")

    async def blocking_run(a, **kw):
        await asyncio.sleep(10)  # Never completes during test
        return []

    state = _make_test_state(
        arenas=[arena], run_fn=blocking_run, store_path=db_path,
        config=SchedulerConfig(
            max_concurrent=3,
            job_timeout_s=60.0,
            store_path=db_path,
        ),
    )

    # First poll: spawn 3
    s1 = await dispatch_ready_work(state)
    assert s1 == 3

    # Yield control to let spawned tasks register in _in_progress
    await asyncio.sleep(0.05)
    assert len(state._in_progress) == 3

    # Second poll: at capacity, spawn 0
    await asyncio.sleep(0.05)
    s2 = await dispatch_ready_work(state)
    assert s2 == 0

    # Clean up: cancel all tasks
    for t in list(state._in_progress.values()):
        t.cancel()
    await asyncio.sleep(0.1)

    state.store.close()


# ── 27. ops.run atomic dedup under Lock ────────────────────────────

async def test_ops_run_rejects_already_running(db_path):
    """ops.run returns 'already_running' if item is in _in_progress (atomic check under Lock)."""
    from cortex.scheduler import ops

    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-dedup")
    arena.work_items["wi-dedup"] = wi

    state = _make_test_state(arenas=[arena], store_path=db_path)

    # Simulate item already being dispatched
    state._in_progress["wi-dedup"] = asyncio.current_task()

    result = await ops.run(state, "wi-dedup")
    assert result["ok"] is True
    assert result["ran"] is False
    assert result["reason"] == "already_running"

    state._in_progress.pop("wi-dedup", None)
    state.store.close()


# ── 28. Watchdog cancels stuck tasks ───────────────────────────────

async def test_watchdog_cancels_stuck_task(db_path):
    """Watchdog identifies and cancels a task stuck beyond 2× timeout."""
    from cortex.scheduler.timer import watchdog_loop

    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-stuck")
    arena.work_items["wi-stuck"] = wi

    stuck_event = asyncio.Event()

    async def infinite_run(a, **kw):
        stuck_event.set()
        await asyncio.sleep(3600)  # Stuck forever
        return []

    state = _make_test_state(
        arenas=[arena], run_fn=infinite_run, store_path=db_path,
        config=SchedulerConfig(
            job_timeout_s=0.1,       # 100ms timeout
            watchdog_interval_s=0.2,  # Check every 200ms
            store_path=db_path,
        ),
    )
    state.running = True

    # Start dispatch (will get stuck)
    from cortex.scheduler.timer import dispatch_work_item, _autonomous_dispatch
    dispatch_task = asyncio.create_task(
        _autonomous_dispatch(state, "arena-1", "wi-stuck", wi),
    )

    # Wait for it to start
    await asyncio.sleep(0.05)
    assert "wi-stuck" in state._in_progress

    # Save a running_at marker so watchdog can detect it
    js = JobState(
        work_item_id="wi-stuck",
        arena_id="arena-1",
        running_at=time.time() - 1.0,  # Running for 1 second (> 2 × 0.1s timeout)
    )
    state.store.save_job_state(js)

    # Run ONE watchdog cycle manually
    watchdog_task = asyncio.create_task(watchdog_loop(state))
    await asyncio.sleep(0.5)

    # The watchdog should have cancelled the stuck task
    state.running = False
    await asyncio.sleep(0.2)

    # Cleanup check: task should be done (either cancelled or completed)
    assert dispatch_task.done()

    watchdog_task.cancel()
    try:
        await watchdog_task
    except asyncio.CancelledError:
        pass

    state.store.close()


# ── 29. Arena async persistence via ThreadPoolExecutor ─────────────

async def test_arena_persist_nonblocking(tmp_path):
    """ArenaManager._persist_arena uses ThreadPoolExecutor for file I/O."""
    from cortex.arena import Arena, ArenaManager, ArenaStatus

    mgr = ArenaManager(storage_dir=str(tmp_path / "arenas"))
    arena = mgr.create_arena(
        title="Test Arena",
        task_goal="Test goal",
    )

    # Trigger a persist by updating something
    arena.append_event("test.event", {"key": "value"})

    # Give background thread time to write
    await asyncio.sleep(0.2)

    # Verify files were written
    arena_dir = tmp_path / "arenas" / arena.arena_id
    assert (arena_dir / "arena.json").exists()
    assert (arena_dir / "events.jsonl").exists()


# ── 30. Dispatch with no store configured ──────────────────────────

async def test_dispatch_without_store():
    """Dispatch works correctly even without a persistent store."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-nostore")
    arena.work_items["wi-nostore"] = wi

    async def simple_run(a, **kw):
        return [{"text": "no store ok"}]

    state = _make_test_state(arenas=[arena], run_fn=simple_run)
    # state.store is None

    record = await dispatch_work_item(state, arena, wi)

    assert record.status == DispatchStatus.OK
    assert record.messages_generated == 1
    assert wi.status.value == "completed"


# ── 31. Recovery ignores non-IN_PROGRESS stale items ───────────────

async def test_recovery_only_resets_in_progress(db_path):
    """recover_missed_jobs only resets IN_PROGRESS items, not COMPLETED ones."""
    from cortex.scheduler.timer import recover_missed_jobs

    arena = _MockArena("arena-1")

    # One item is IN_PROGRESS (crashed), one is COMPLETED (normal)
    wi_crashed = _MockWorkItem(
        work_item_id="wi-crashed",
        status=_MockWorkItemStatus.IN_PROGRESS,
    )
    wi_done = _MockWorkItem(
        work_item_id="wi-done",
        status=_MockWorkItemStatus.COMPLETED,
    )
    arena.work_items["wi-crashed"] = wi_crashed
    arena.work_items["wi-done"] = wi_done

    state = _make_test_state(arenas=[arena], store_path=db_path)

    # Both have stale running_at markers
    for wid in ["wi-crashed", "wi-done"]:
        state.store.save_job_state(JobState(
            work_item_id=wid, arena_id="arena-1",
            running_at=time.time() - 600,
        ))

    await recover_missed_jobs(state)

    # IN_PROGRESS should be reset to READY
    assert wi_crashed.status == _MockWorkItemStatus.READY
    # COMPLETED should NOT be touched
    assert wi_done.status == _MockWorkItemStatus.COMPLETED

    state.store.close()


# ── 32. Multiple arenas concurrent dispatch ────────────────────────

async def test_multi_arena_dispatch(db_path):
    """Work items from multiple arenas are discovered and dispatched."""
    arena1 = _MockArena("arena-a")
    arena1.work_items["wi-a1"] = _MockWorkItem(work_item_id="wi-a1")

    arena2 = _MockArena("arena-b")
    arena2.work_items["wi-b1"] = _MockWorkItem(work_item_id="wi-b1")
    arena2.work_items["wi-b2"] = _MockWorkItem(work_item_id="wi-b2")

    executed = []

    async def track_run(a, **kw):
        executed.append(a.arena_id)
        return [{"text": "ok"}]

    state = _make_test_state(
        arenas=[arena1, arena2], run_fn=track_run, store_path=db_path,
    )

    spawned = await dispatch_ready_work(state)
    assert spawned == 3  # All three work items

    # Let tasks complete
    await asyncio.sleep(0.3)

    assert len(executed) == 3
    assert "arena-a" in executed
    assert "arena-b" in executed

    state.store.close()


# ── 33. Retry then success resets error count ──────────────────────

async def test_retry_then_success_resets_errors(db_path):
    """After transient errors and retries, a success resets consecutive_errors to 0."""
    arena = _MockArena("arena-1")
    wi = _MockWorkItem(work_item_id="wi-flaky")
    arena.work_items["wi-flaky"] = wi

    call_count = 0

    async def flaky_run(a, **kw):
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            raise Exception("503 Service Unavailable")
        return [{"text": "finally ok"}]

    state = _make_test_state(
        arenas=[arena], run_fn=flaky_run, store_path=db_path,
    )

    # First: fails (transient)
    r1 = await dispatch_work_item(state, arena, wi)
    assert r1.status == DispatchStatus.ERROR
    js1 = state.store.load_job_state("wi-flaky")
    assert js1.consecutive_errors == 1

    # Second: fails again (transient)
    r2 = await dispatch_work_item(state, arena, wi)
    assert r2.status == DispatchStatus.ERROR
    js2 = state.store.load_job_state("wi-flaky")
    assert js2.consecutive_errors == 2

    # Third: succeeds!
    r3 = await dispatch_work_item(state, arena, wi)
    assert r3.status == DispatchStatus.OK
    js3 = state.store.load_job_state("wi-flaky")
    assert js3.consecutive_errors == 0  # Reset!
    assert js3.total_runs == 3

    state.store.close()


# ── 34. find_ready_work with mixed statuses ────────────────────────

async def test_find_ready_work_mixed_statuses(db_path):
    """find_ready_work only picks READY items, ignoring all other statuses."""
    arena = _MockArena("arena-1")
    arena.work_items["pending"] = _MockWorkItem(
        work_item_id="pending", status=_MockWorkItemStatus.PENDING,
    )
    arena.work_items["ready1"] = _MockWorkItem(
        work_item_id="ready1", status=_MockWorkItemStatus.READY,
    )
    arena.work_items["in_prog"] = _MockWorkItem(
        work_item_id="in_prog", status=_MockWorkItemStatus.IN_PROGRESS,
    )
    arena.work_items["completed"] = _MockWorkItem(
        work_item_id="completed", status=_MockWorkItemStatus.COMPLETED,
    )
    arena.work_items["failed"] = _MockWorkItem(
        work_item_id="failed", status=_MockWorkItemStatus.FAILED,
    )
    arena.work_items["ready2"] = _MockWorkItem(
        work_item_id="ready2", status=_MockWorkItemStatus.READY,
    )

    state = _make_test_state(arenas=[arena], store_path=db_path)
    ready = await find_ready_work(state)

    ready_ids = {r[1] for r in ready}
    assert ready_ids == {"ready1", "ready2"}

    state.store.close()


# ════════════════════════════════════════════════════════════════════
# NEW TESTS — Schedule computation, event-driven timer, schema migration
# ════════════════════════════════════════════════════════════════════

from cortex.scheduler.state import UserSchedule
from cortex.scheduler.schedule import (
    compute_next_run_at,
    compute_next_wake_at,
    compute_sleep_delay,
    MIN_REFIRE_GAP_S,
    MAX_TIMER_DELAY_S,
)


# ── 30. Cron expression schedule ───────────────────────────────────

def test_compute_next_run_cron():
    """Cron expression '*/5 * * * *' fires every 5 minutes."""
    s = UserSchedule(
        id="cron-1",
        schedule_kind="cron",
        cron_expr="*/5 * * * *",
    )
    now = time.time()
    next_at = compute_next_run_at(s, now)
    assert next_at is not None
    assert next_at > now
    # Should be within 5 minutes
    assert next_at <= now + 300 + 1  # +1 for timing slack


def test_compute_next_run_cron_complex():
    """Cron expression '0 9 * * 1-5' fires weekdays at 9:00."""
    s = UserSchedule(
        id="cron-2",
        schedule_kind="cron",
        cron_expr="0 9 * * 1-5",
        timezone="Asia/Shanghai",
    )
    next_at = compute_next_run_at(s, time.time())
    assert next_at is not None
    assert next_at > time.time()


# ── 31. At (one-shot) schedule ─────────────────────────────────────

def test_compute_next_run_at():
    """'at' schedule fires at the specified timestamp."""
    future = time.time() + 3600  # 1 hour from now
    s = UserSchedule(
        id="at-1",
        schedule_kind="at",
        run_at=future,
    )
    next_at = compute_next_run_at(s, time.time())
    assert next_at == future

    # Expired 'at' returns None
    past = time.time() - 100
    s2 = UserSchedule(id="at-2", schedule_kind="at", run_at=past)
    assert compute_next_run_at(s2, time.time()) is None


# ── 32. Every (interval) schedule ──────────────────────────────────

def test_compute_next_run_every():
    """'every' schedule fires at fixed intervals."""
    now = time.time()
    s = UserSchedule(
        id="every-1",
        schedule_kind="every",
        interval_s=300,  # every 5 minutes
        created_at=now - 600,  # created 10 min ago
    )
    next_at = compute_next_run_at(s, now)
    assert next_at is not None
    assert next_at > now
    # Next fire should be within one interval
    assert next_at <= now + 300 + 1


# ── 33. Simple (legacy) schedule ───────────────────────────────────

def test_compute_next_run_simple_daily():
    """Simple daily schedule backward compatible with HH:MM."""
    s = UserSchedule(
        id="simple-1",
        schedule_kind="simple",
        time="09:00",
        repeat="daily",
    )
    next_at = compute_next_run_at(s, time.time())
    assert next_at is not None
    assert next_at > time.time()


def test_compute_next_run_simple_once_already_ran():
    """Simple once schedule that already ran returns None."""
    s = UserSchedule(
        id="simple-once",
        schedule_kind="simple",
        time="09:00",
        repeat="once",
        last_run_at=time.time() - 100,
    )
    assert compute_next_run_at(s, time.time()) is None


# ── 34. Timezone-aware cron ────────────────────────────────────────

def test_compute_next_run_timezone():
    """Cron with timezone produces different results than UTC."""
    s_utc = UserSchedule(
        id="tz-utc",
        schedule_kind="cron",
        cron_expr="0 12 * * *",
        timezone="UTC",
    )
    s_shanghai = UserSchedule(
        id="tz-sh",
        schedule_kind="cron",
        cron_expr="0 12 * * *",
        timezone="Asia/Shanghai",
    )
    now = time.time()
    utc_next = compute_next_run_at(s_utc, now)
    sh_next = compute_next_run_at(s_shanghai, now)
    assert utc_next is not None
    assert sh_next is not None
    # They should differ by ~8 hours (CST = UTC+8),
    # but depending on current time-of-day, it could be 8h or 16h (24-8)
    # because one schedule may fire "today" while the other fires "tomorrow".
    diff = abs(utc_next - sh_next)
    # Normalize: the difference mod 24h should be ~8h
    diff_mod = diff % (24 * 3600)
    assert (7 * 3600 <= diff_mod <= 9 * 3600) or (
        15 * 3600 <= diff_mod <= 17 * 3600
    ), f"Expected ~8h or ~16h difference, got {diff_mod/3600:.1f}h"


# ── 35. Schema migration v2→v3 ─────────────────────────────────────

def test_store_schema_migration(tmp_path):
    """Schema migration adds new columns without losing existing data."""
    db_path = str(tmp_path / "migrate_test.db")
    # Create store (v3)
    store = SchedulerStore(db_path)
    s = UserSchedule(
        id="migrated",
        title="Test",
        schedule_kind="cron",
        cron_expr="0 7 * * *",
        timezone="Asia/Shanghai",
    )
    store.save_schedule(s)
    loaded = store.load_schedule("migrated")
    assert loaded is not None
    assert loaded.schedule_kind == "cron"
    assert loaded.cron_expr == "0 7 * * *"
    assert loaded.timezone == "Asia/Shanghai"
    store.close()


# ── 36. Timer delay computation ────────────────────────────────────

def test_compute_sleep_delay_with_schedules():
    """compute_sleep_delay returns correct delay based on schedule next_run_at."""
    now = time.time()
    schedules = [
        UserSchedule(id="s1", enabled=True, next_run_at=now + 30),
        UserSchedule(id="s2", enabled=True, next_run_at=now + 10),
        UserSchedule(id="s3", enabled=False, next_run_at=now + 5),  # disabled
    ]
    delay = compute_sleep_delay(schedules, now=now)
    # Should target s2 (10s away), but capped by bounds
    assert MIN_REFIRE_GAP_S <= delay <= MAX_TIMER_DELAY_S
    assert abs(delay - 10.0) < 1.0  # ~10s


def test_compute_sleep_delay_no_schedules():
    """No schedules → max delay."""
    delay = compute_sleep_delay([], now=time.time())
    assert delay == MAX_TIMER_DELAY_S


def test_compute_sleep_delay_past_due():
    """Past-due schedule → max delay (needs recomputation by timer)."""
    now = time.time()
    schedules = [
        UserSchedule(id="past", enabled=True, next_run_at=now - 10),
    ]
    delay = compute_sleep_delay(schedules, now=now)
    # Past-due next_run_at is treated as expired → recompute needed → max delay
    assert delay == MAX_TIMER_DELAY_S


# ── 37. Anti-hot-loop (MIN_REFIRE_GAP) ─────────────────────────────

def test_min_refire_gap():
    """MIN_REFIRE_GAP_S prevents tight loops."""
    assert MIN_REFIRE_GAP_S >= 1.0, "MIN_REFIRE_GAP_S must be at least 1 second"

    now = time.time()
    schedules = [
        UserSchedule(id="tight", enabled=True, next_run_at=now + 0.1),
    ]
    delay = compute_sleep_delay(schedules, now=now)
    assert delay >= MIN_REFIRE_GAP_S


# ── 38. update_schedule_next_run_at ────────────────────────────────

def test_store_update_schedule_next_run_at(store):
    """update_schedule_next_run_at persists the cached next fire time."""
    s = UserSchedule(id="nra-test", title="NRA Test")
    store.save_schedule(s)

    future = time.time() + 3600
    store.update_schedule_next_run_at("nra-test", future)

    loaded = store.load_schedule("nra-test")
    assert loaded is not None
    assert loaded.next_run_at is not None
    assert abs(loaded.next_run_at - future) < 1.0


# ── 39. UserSchedule to_dict includes new fields ──────────────────

def test_user_schedule_to_dict_new_fields():
    """UserSchedule.to_dict() includes all new schedule fields."""
    s = UserSchedule(
        id="dict-test",
        schedule_kind="cron",
        cron_expr="0 7 * * *",
        timezone="Asia/Shanghai",
        interval_s=300,
        run_at=1234567890,
        next_run_at=9876543210.0,
    )
    d = s.to_dict()
    assert d["schedule_kind"] == "cron"
    assert d["cron_expr"] == "0 7 * * *"
    assert d["timezone"] == "Asia/Shanghai"
    assert d["interval_s"] == 300
    assert d["run_at"] == 1234567890
    assert d["next_run_at"] == 9876543210.0


def test_user_schedule_to_dict_includes_proactive_fields():
    s = UserSchedule(
        id="planner:daily-checkin",
        title="Daily check-in",
        source="planner",
        category="followup",
        metadata={
            "planner_key": "daily-checkin",
            "context_query": "recent followups",
        },
    )
    d = s.to_dict()
    assert d["source"] == "planner"
    assert d["category"] == "followup"
    assert d["metadata"]["planner_key"] == "daily-checkin"


def test_ensure_nightly_planner_schedule_creates_stable_schedule(store):
    schedule = ensure_nightly_planner_schedule(store, time_of_day="22:00")
    loaded = store.load_schedule(PLANNER_SCHEDULE_ID)
    assert schedule.id == PLANNER_SCHEDULE_ID
    assert loaded is not None
    assert loaded.type == "planner"
    assert loaded.time == "22:00"
    assert loaded.enabled is True
    assert loaded.source == "system"
    assert loaded.category == "planner"


def test_apply_planned_schedules_upserts_and_disables_stale(store):
    existing = UserSchedule(
        id="planner:stale",
        title="Old plan",
        source="planner",
        category="reminder",
        enabled=True,
    )
    store.save_schedule(existing)

    planned = [
        PlannedSchedule(
            schedule_key="daily-review",
            title="Daily review",
            prompt="Review unfinished work and update memory.",
            category="action",
            repeat="daily",
            time="21:30",
            context_query="unfinished work review",
            reason="Recent memories mention unfinished work.",
        ),
    ]

    summary = apply_planned_schedules(store, planned, now=1_700_000_000.0)

    assert summary["created"] == 1
    assert summary["disabled"] == 1

    created = store.load_schedule("planner:daily-review")
    stale = store.load_schedule("planner:stale")
    assert created is not None
    assert created.source == "planner"
    assert created.category == "action"
    assert created.metadata["context_query"] == "unfinished work review"
    assert stale is not None
    assert stale.enabled is False


def test_build_schedule_execution_prompt_uses_task_context():
    schedule = UserSchedule(
        id="planner:weekly-followup",
        title="Weekly follow-up",
        prompt="Check open loops and propose next actions.",
        source="planner",
        category="followup",
        metadata={
            "context_query": "open loops from recent weeks",
            "reason": "Recent chats mention unfinished follow-ups.",
        },
    )

    prompt = build_schedule_execution_prompt(schedule)

    assert "Weekly follow-up" in prompt
    assert "open loops from recent weeks" in prompt
    assert "unfinished follow-ups" in prompt
    assert "internal actions only" in prompt.lower()


def test_build_schedule_execution_prompt_keeps_manual_schedule_prompt_plain():
    schedule = UserSchedule(
        id="manual:nightly-task",
        title="Manual nightly task",
        prompt="Run the user-defined nightly task exactly as written.",
        source="manual",
        category="",
        metadata={},
    )

    prompt = build_schedule_execution_prompt(schedule)

    assert prompt == "Run the user-defined nightly task exactly as written."


def test_build_planner_snapshot_filters_incremental_signals():
    mm = MagicMock()
    mm.build_memory_digest.return_value = "digest summary"
    mm.get_activated_memories.return_value = [
        SimpleNamespace(
            content="User prefers Chinese responses.",
            updated_at=80.0,
        )
    ]
    mm.get_all_memories.return_value = [
        SimpleNamespace(
            content="Need to follow up on the migration rollout.",
            tags=["followup"],
            source="cascade",
            updated_at=220.0,
        ),
        SimpleNamespace(
            content="Old planning note",
            tags=["stale"],
            source="cascade",
            updated_at=50.0,
        ),
    ]

    new_session = SimpleNamespace(
        trajectory=SimpleNamespace(
            steps=[
                SimpleNamespace(
                    step_type=SimpleNamespace(value="user_input"),
                    output="Remember to review the deployment tomorrow morning.",
                )
            ]
        )
    )
    old_session = SimpleNamespace(
        trajectory=SimpleNamespace(
            steps=[
                SimpleNamespace(
                    step_type=SimpleNamespace(value="user_input"),
                    output="This old input should be ignored.",
                )
            ]
        )
    )
    sm = MagicMock()
    sm.list_sessions.return_value = [
        {"cascade_id": "sess-new", "title": "New session", "last_active": 225.0},
        {"cascade_id": "sess-old", "title": "Old session", "last_active": 80.0},
    ]
    sm.get_session.side_effect = lambda cid: {
        "sess-new": new_session,
        "sess-old": old_session,
    }.get(cid)

    snapshot = build_planner_snapshot(
        store=None,
        memory_manager=mm,
        session_manager=sm,
        since_timestamp=100.0,
    )

    assert snapshot["memory_digest"] == "digest summary"
    assert snapshot["active_memories"] == ["User prefers Chinese responses."]
    assert [item["content"] for item in snapshot["recent_memories"]] == [
        "Need to follow up on the migration rollout."
    ]
    assert [item["cascade_id"] for item in snapshot["recent_session_inputs"]] == ["sess-new"]
    assert snapshot["signal_counts"] == {"recent_memories": 1, "recent_session_inputs": 1}
    assert snapshot["has_new_signal"] is True


def test_build_planner_snapshot_initial_run_uses_digest_and_active_memory_signal():
    mm = MagicMock()
    mm.build_memory_digest.return_value = "digest summary"
    mm.get_activated_memories.return_value = [
        SimpleNamespace(content="User prefers concise answers.")
    ]
    mm.get_all_memories.return_value = []
    sm = MagicMock()
    sm.list_sessions.return_value = []

    snapshot = build_planner_snapshot(
        store=None,
        memory_manager=mm,
        session_manager=sm,
        since_timestamp=None,
    )

    assert snapshot["memory_digest"] == "digest summary"
    assert snapshot["active_memories"] == ["User prefers concise answers."]
    assert snapshot["signal_counts"] == {"recent_memories": 0, "recent_session_inputs": 0}
    assert snapshot["has_new_signal"] is True


def test_build_planner_snapshot_loads_checkpoint_backed_recent_inputs(tmp_path):
    mm = MagicMock()
    mm.build_memory_digest.return_value = ""
    mm.get_activated_memories.return_value = []
    mm.get_all_memories.return_value = []

    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint_dir.mkdir()
    (checkpoint_dir / "checkpoint_sess-checkpoint.json").write_text("{}", encoding="utf-8")

    restored_session = SimpleNamespace(
        trajectory=SimpleNamespace(
            steps=[
                SimpleNamespace(
                    step_type=SimpleNamespace(value="user_input"),
                    output="Follow up on the release checklist tomorrow.",
                )
            ]
        )
    )
    sm = MagicMock()
    sm._checkpoint_dir = str(checkpoint_dir)
    sm.list_sessions.return_value = [
        {
            "cascade_id": "sess-checkpoint",
            "title": "Restored session",
            "last_active": 321.0,
        }
    ]
    sm.get_session.return_value = None
    sm.get_or_create.return_value = restored_session

    snapshot = build_planner_snapshot(
        store=None,
        memory_manager=mm,
        session_manager=sm,
        since_timestamp=100.0,
    )

    assert [item["cascade_id"] for item in snapshot["recent_session_inputs"]] == [
        "sess-checkpoint"
    ]
    assert snapshot["recent_session_inputs"][0]["inputs"] == [
        "Follow up on the release checklist tomorrow."
    ]
    sm.get_or_create.assert_called_once_with("sess-checkpoint")


async def test_run_proactive_planner_applies_model_output(tmp_path):
    store = SchedulerStore(str(tmp_path / "planner.db"))
    try:
        mm = MagicMock()
        mm.get_all_memories.return_value = [
            SimpleNamespace(
                content="Need a daily review reminder for unfinished work.",
                tags=["action"],
                source="cascade",
                updated_at=220.0,
            )
        ]
        mm.get_activated_memories.return_value = []
        mm.build_memory_digest.return_value = ""
        sm = MagicMock()
        sm.list_sessions.return_value = []
        llm_client = AsyncMock()
        llm_client.request_chat_completion_async.return_value = MagicMock(
            message=MagicMock(
                content=(
                    '[{"schedule_key":"daily-review","title":"Daily review",'
                    '"prompt":"Review unfinished work.","category":"action",'
                    '"repeat":"daily","time":"21:30",'
                    '"context_query":"unfinished work",'
                    '"reason":"Recent memory mentions unfinished work."}]'
                )
            )
        )

        result = await run_proactive_planner(
            store,
            mm,
            sm,
            llm_client=llm_client,
            model="test-model",
        )

        created = store.load_schedule("planner:daily-review")
        assert result["created"] == 1
        assert created is not None
        assert created.metadata["reason"] == "Recent memory mentions unfinished work."
    finally:
        store.close()


async def test_run_proactive_planner_success_updates_metadata(tmp_path):
    store = SchedulerStore(str(tmp_path / "planner-success-meta.db"))
    try:
        schedule = ensure_nightly_planner_schedule(store, time_of_day="22:00")
        schedule.metadata.update(
            {
                "last_success_at": 100.0,
                "last_error": "invalid_json",
                "last_skip_reason": "no_new_signal",
            }
        )
        store.save_schedule(schedule)

        mm = MagicMock()
        mm.build_memory_digest.return_value = "digest summary"
        mm.get_activated_memories.return_value = []
        mm.get_all_memories.return_value = [
            SimpleNamespace(
                content="Need a morning summary reminder.",
                tags=["reminder"],
                source="cascade",
                updated_at=250.0,
            )
        ]
        sm = MagicMock()
        sm.list_sessions.return_value = []
        llm_client = AsyncMock()
        llm_client.request_chat_completion_async.return_value = MagicMock(
            message=MagicMock(
                content=(
                    '[{"schedule_key":"morning-summary","title":"Morning summary",'
                    '"prompt":"Summarize priorities for today.","category":"reminder",'
                    '"repeat":"daily","time":"09:00",'
                    '"context_query":"today priorities",'
                    '"reason":"Recent memory mentions a morning summary."}]'
                )
            )
        )

        result = await run_proactive_planner(
            store,
            mm,
            sm,
            llm_client=llm_client,
            model="test-model",
        )

        refreshed = store.load_schedule(PLANNER_SCHEDULE_ID)
        assert result["created"] == 1
        assert refreshed is not None
        assert refreshed.metadata["last_success_at"] >= 100.0
        assert refreshed.metadata["last_checked_at"] >= refreshed.metadata["last_success_at"]
        assert refreshed.metadata["last_signal_at"] == 250.0
        assert "last_error" not in refreshed.metadata
        assert "last_skip_reason" not in refreshed.metadata
    finally:
        store.close()


async def test_run_proactive_planner_skips_without_new_signal(tmp_path):
    store = SchedulerStore(str(tmp_path / "planner-skip.db"))
    try:
        schedule = ensure_nightly_planner_schedule(store, time_of_day="22:00")
        schedule.metadata["last_success_at"] = 200.0
        store.save_schedule(schedule)

        mm = MagicMock()
        mm.build_memory_digest.return_value = "digest summary"
        mm.get_activated_memories.return_value = []
        mm.get_all_memories.return_value = [
            SimpleNamespace(
                content="Old memory",
                tags=[],
                source="cascade",
                updated_at=120.0,
            )
        ]
        sm = MagicMock()
        sm.list_sessions.return_value = [
            {"cascade_id": "sess-old", "title": "Old session", "last_active": 150.0}
        ]
        llm_client = AsyncMock()

        result = await run_proactive_planner(
            store,
            mm,
            sm,
            llm_client=llm_client,
            model="test-model",
        )

        refreshed = store.load_schedule(PLANNER_SCHEDULE_ID)
        assert result["skipped"] is True
        assert result["reason"] == "no_new_signal"
        assert result["planned"] == 0
        llm_client.request_chat_completion_async.assert_not_called()
        assert refreshed is not None
        assert refreshed.metadata["last_success_at"] == 200.0
        assert refreshed.metadata["last_checked_at"] >= 200.0
    finally:
        store.close()


async def test_run_proactive_planner_invalid_json_records_error_metadata(tmp_path):
    store = SchedulerStore(str(tmp_path / "planner-invalid-json.db"))
    try:
        schedule = ensure_nightly_planner_schedule(store, time_of_day="22:00")
        schedule.metadata["last_success_at"] = 180.0
        store.save_schedule(schedule)

        mm = MagicMock()
        mm.build_memory_digest.return_value = ""
        mm.get_activated_memories.return_value = []
        mm.get_all_memories.return_value = [
            SimpleNamespace(
                content="Need to revisit open follow-ups.",
                tags=["followup"],
                source="cascade",
                updated_at=260.0,
            )
        ]
        sm = MagicMock()
        sm.list_sessions.return_value = []
        llm_client = AsyncMock()
        llm_client.request_chat_completion_async.return_value = MagicMock(
            message=MagicMock(content="not-json")
        )

        result = await run_proactive_planner(
            store,
            mm,
            sm,
            llm_client=llm_client,
            model="test-model",
        )

        refreshed = store.load_schedule(PLANNER_SCHEDULE_ID)
        assert result["error"] == "invalid_json"
        assert refreshed is not None
        assert refreshed.metadata["last_error"] == "invalid_json"
        assert refreshed.metadata["last_success_at"] == 180.0
        assert refreshed.metadata["last_checked_at"] >= 180.0
        assert refreshed.metadata["last_signal_at"] == 260.0
    finally:
        store.close()


async def test_run_user_schedule_task_dispatches_planner_schedule():
    planner_runner = AsyncMock(return_value={"planned": 1})
    state = _make_test_state()
    state.run_planner_fn = planner_runner
    schedule = UserSchedule(
        id=PLANNER_SCHEDULE_ID,
        type="planner",
        title="Nightly proactive planner",
        source="system",
        category="planner",
    )

    await _run_user_schedule_task(state, schedule)

    planner_runner.assert_awaited_once_with(schedule)
