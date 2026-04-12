"""Route-level regression tests for user schedules."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cortex.scheduler.state import UserSchedule
from cortex.scheduler.store import SchedulerStore
from routes.schedules import router


@pytest.fixture
def schedule_app(tmp_path):
    app = FastAPI()
    app.include_router(router)
    store = SchedulerStore(str(tmp_path / "schedule-routes.db"))
    app.state.scheduler = SimpleNamespace(
        state=SimpleNamespace(store=store),
    )
    yield app, store
    store.close()


def test_create_and_list_schedule_preserves_proactive_fields(schedule_app):
    app, store = schedule_app
    client = TestClient(app)

    create_response = client.post(
        "/v1/schedules",
        json={
            "type": "task",
            "title": "Planner-created follow-up",
            "prompt": "Check open loops from recent conversations.",
            "time": "09:30",
            "repeat": "weekdays",
            "source": "planner",
            "category": "followup",
            "metadata": {
                "planner_key": "weekday-open-loops",
                "reason": "Recent chats mention unfinished work.",
            },
        },
    )

    assert create_response.status_code == 200
    created = create_response.json()["schedule"]
    assert created["source"] == "planner"
    assert created["category"] == "followup"
    assert created["metadata"]["planner_key"] == "weekday-open-loops"

    list_response = client.get("/v1/schedules")

    assert list_response.status_code == 200
    schedules = list_response.json()["schedules"]
    assert [item["id"] for item in schedules] == [created["id"]]
    assert schedules[0]["metadata"]["reason"] == "Recent chats mention unfinished work."
    assert store.load_schedule(created["id"]).source == "planner"


def test_run_planner_schedule_uses_request_app_runner(schedule_app):
    app, store = schedule_app
    planner_schedule = UserSchedule(
        id="planner:nightly-review",
        type="planner",
        title="Nightly proactive planner",
        source="system",
        category="planner",
    )
    store.save_schedule(planner_schedule)

    planner_runner = AsyncMock(return_value={"planned": 2, "created": 1})
    app.state.run_proactive_planner = planner_runner
    client = TestClient(app)

    response = client.post("/v1/schedules/planner:nightly-review/run")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["type"] == "planner"
    assert payload["result"]["planned"] == 2
    planner_runner.assert_awaited_once()
    called_schedule = planner_runner.await_args.args[0]
    assert called_schedule.id == "planner:nightly-review"
    assert store.load_schedule("planner:nightly-review").last_run_at is not None


def test_run_planner_schedule_returns_503_without_runner(schedule_app):
    app, store = schedule_app
    store.save_schedule(
        UserSchedule(
            id="planner:missing-runner",
            type="planner",
            title="Nightly proactive planner",
            source="system",
            category="planner",
        )
    )
    client = TestClient(app)

    response = client.post("/v1/schedules/planner:missing-runner/run")

    assert response.status_code == 503
    assert response.json()["error"] == "planner runner not available"


def test_run_planner_schedule_returns_skip_payload(schedule_app):
    app, store = schedule_app
    store.save_schedule(
        UserSchedule(
            id="planner:skip-case",
            type="planner",
            title="Nightly proactive planner",
            source="system",
            category="planner",
        )
    )
    planner_runner = AsyncMock(
        return_value={
            "planned": 0,
            "created": 0,
            "updated": 0,
            "disabled": 0,
            "skipped": True,
            "reason": "no_new_signal",
            "signal_counts": {"recent_memories": 0, "recent_session_inputs": 0},
        }
    )
    app.state.run_proactive_planner = planner_runner
    client = TestClient(app)

    response = client.post("/v1/schedules/planner:skip-case/run")

    assert response.status_code == 200
    payload = response.json()
    assert payload["type"] == "planner"
    assert payload["result"]["skipped"] is True
    assert payload["result"]["reason"] == "no_new_signal"


def test_run_task_schedule_uses_server_runner(schedule_app):
    app, store = schedule_app
    store.save_schedule(
        UserSchedule(
            id="manual:refresh-dashboard",
            type="task",
            title="Refresh dashboard",
            prompt="Refresh the internal dashboard and summarize status.",
            source="manual",
        )
    )
    client = TestClient(app)

    with patch(
        "server._run_scheduled_prompt",
        AsyncMock(return_value="Execution completed in cascade test-cascade"),
    ) as prompt_runner:
        response = client.post("/v1/schedules/manual:refresh-dashboard/run")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["type"] == "task"
    assert "test-cascade" in payload["result"]
    prompt_runner.assert_awaited_once()
    called_schedule = prompt_runner.await_args.args[0]
    assert called_schedule.id == "manual:refresh-dashboard"
    assert store.load_schedule("manual:refresh-dashboard").last_run_at is not None
