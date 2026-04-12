# Proactive Scheduler Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a nightly planner that turns memory plus recent checkpoints into auto-managed reminder, followup, and internal action schedules, while keeping per-run execution context lightweight.

**Architecture:** Extend `UserSchedule` so planner-managed schedules can be identified and updated safely. Add a dedicated proactive planner service that runs nightly, reads recent memories and checkpoint-backed session inputs, asks the utility model for schedule proposals, and applies those proposals to the existing SQLite schedule store. Scheduled execution keeps using the existing runner, but builds a task-scoped prompt so each run retrieves only relevant memory instead of reusing one long-lived session.

**Tech Stack:** Python, FastAPI, existing `SchedulerStore`, existing `MemoryManager`, checkpoint-backed `SessionManager`, Flutter schedule UI, pytest/anyio.

---

### Task 1: Add Regression Tests For Planner Metadata And Prompt Assembly

**Files:**
- Modify: `tests/test_scheduler.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_user_schedule_to_dict_includes_proactive_fields():
    s = UserSchedule(
        id="planner:daily-checkin",
        title="Daily check-in",
        source="planner",
        category="followup",
        metadata={"planner_key": "daily-checkin", "context_query": "recent followups"},
    )
    d = s.to_dict()
    assert d["source"] == "planner"
    assert d["category"] == "followup"
    assert d["metadata"]["planner_key"] == "daily-checkin"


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
    assert created is not None and created.source == "planner"
    assert created.category == "action"
    assert created.metadata["context_query"] == "unfinished work review"
    assert stale is not None and stale.enabled is False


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

    prompt = _build_schedule_execution_prompt(schedule)

    assert "Weekly follow-up" in prompt
    assert "open loops from recent weeks" in prompt
    assert "unfinished follow-ups" in prompt
    assert "internal actions only" in prompt.lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_scheduler.py -k "proactive or prompt_uses_task_context or proactive_fields" -v`
Expected: FAIL because `PlannedSchedule`, `apply_planned_schedules`, proactive schedule fields, and `_build_schedule_execution_prompt` do not exist yet.

- [ ] **Step 3: Write minimal implementation**

```python
@dataclass
class UserSchedule:
    ...
    source: str = "manual"
    category: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
```

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_scheduler.py -k "proactive or prompt_uses_task_context or proactive_fields" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_scheduler.py cortex/scheduler/state.py cortex/scheduler/store.py cortex/scheduler/proactive.py server.py
git commit -m "feat: add proactive schedule metadata"
```

### Task 2: Add Nightly Planner Service

**Files:**
- Create: `cortex/scheduler/proactive.py`
- Modify: `server.py`
- Modify: `cortex/scheduler/timer.py`

- [ ] **Step 1: Write the failing test**

```python
def test_ensure_nightly_planner_schedule_creates_stable_schedule(store):
    schedule = ensure_nightly_planner_schedule(store, time_of_day="22:00")
    loaded = store.load_schedule(PLANNER_SCHEDULE_ID)
    assert schedule.id == PLANNER_SCHEDULE_ID
    assert loaded is not None
    assert loaded.type == "planner"
    assert loaded.time == "22:00"
    assert loaded.enabled is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_scheduler.py -k "nightly_planner_schedule" -v`
Expected: FAIL because `ensure_nightly_planner_schedule` and `PLANNER_SCHEDULE_ID` do not exist yet.

- [ ] **Step 3: Write minimal implementation**

```python
PLANNER_SCHEDULE_ID = "system:proactive-nightly-planner"

def ensure_nightly_planner_schedule(store: SchedulerStore, *, time_of_day: str = "22:00") -> UserSchedule:
    existing = store.load_schedule(PLANNER_SCHEDULE_ID)
    enabled = existing.enabled if existing is not None else True
    schedule = UserSchedule(
        id=PLANNER_SCHEDULE_ID,
        type="planner",
        title="Nightly proactive planner",
        prompt="",
        time=time_of_day,
        repeat="daily",
        enabled=enabled,
        source="system",
        category="planner",
    )
    schedule.next_run_at = compute_next_run_at(schedule)
    store.save_schedule(schedule)
    return schedule
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_scheduler.py -k "nightly_planner_schedule" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_scheduler.py cortex/scheduler/proactive.py server.py cortex/scheduler/timer.py
git commit -m "feat: add nightly proactive planner"
```

### Task 3: Teach The Planner To Upsert Reminder, Followup, And Action Schedules

**Files:**
- Modify: `cortex/scheduler/proactive.py`
- Modify: `cortex/scheduler/store.py`
- Test: `tests/test_scheduler.py`

- [ ] **Step 1: Write the failing test**

```python
async def test_run_proactive_planner_applies_model_output(tmp_path):
    store = SchedulerStore(str(tmp_path / "planner.db"))
    mm = MagicMock()
    mm.get_all_memories.return_value = []
    sm = MagicMock()
    sm.list_sessions.return_value = []
    llm_client = AsyncMock()
    llm_client.request_chat_completion_async.return_value = MagicMock(
        message=MagicMock(
            content='[{"schedule_key":"daily-review","title":"Daily review","prompt":"Review unfinished work.","category":"action","repeat":"daily","time":"21:30","context_query":"unfinished work","reason":"Recent memory mentions unfinished work."}]'
        )
    )

    result = await run_proactive_planner(store, mm, sm, llm_client=llm_client, model="test-model")

    created = store.load_schedule("planner:daily-review")
    assert result["created"] == 1
    assert created is not None
    assert created.metadata["reason"] == "Recent memory mentions unfinished work."
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_scheduler.py -k "run_proactive_planner_applies_model_output" -v`
Expected: FAIL because `run_proactive_planner` does not exist yet.

- [ ] **Step 3: Write minimal implementation**

```python
async def run_proactive_planner(...):
    snapshot = build_planner_snapshot(...)
    result = await llm_client.request_chat_completion_async(...)
    planned = parse_planned_schedules(result.message.content)
    return apply_planned_schedules(store, planned)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_scheduler.py -k "run_proactive_planner_applies_model_output" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_scheduler.py cortex/scheduler/proactive.py cortex/scheduler/store.py
git commit -m "feat: auto-manage proactive schedules"
```

### Task 4: Use Task-Scoped Prompt Assembly During Scheduled Execution

**Files:**
- Modify: `server.py`
- Modify: `cortex/scheduler/timer.py`
- Test: `tests/test_scheduler.py`

- [ ] **Step 1: Write the failing test**

```python
async def test_run_user_schedule_task_dispatches_planner_schedule():
    state = _make_test_state()
    schedule = UserSchedule(
        id=PLANNER_SCHEDULE_ID,
        type="planner",
        title="Nightly proactive planner",
        source="system",
        category="planner",
    )

    with patch("cortex.scheduler.timer._run_proactive_planner_task", new=AsyncMock()) as planner_mock:
        await _run_user_schedule_task(state, schedule)

    planner_mock.assert_awaited_once()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_scheduler.py -k "dispatches_planner_schedule" -v`
Expected: FAIL because planner dispatch is not separated yet.

- [ ] **Step 3: Write minimal implementation**

```python
async def _run_user_schedule_task(state: SchedulerState, schedule: UserSchedule) -> None:
    if schedule.type == "planner":
        result = await _run_proactive_planner_task(schedule)
    else:
        result = await _run_scheduled_prompt(schedule)
```

```python
def _build_schedule_execution_prompt(schedule: UserSchedule) -> str:
    ...
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_scheduler.py -k "dispatches_planner_schedule or prompt_uses_task_context" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_scheduler.py cortex/scheduler/timer.py server.py
git commit -m "feat: scope scheduled task execution context"
```
