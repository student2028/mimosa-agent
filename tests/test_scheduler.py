"""Tests for background scheduler: cron matching, tick evaluation, DB, and REST routes."""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cortex.core.cron import is_cron_match, match_cron_field
from cortex.schedules.schedule import UserSchedule, compute_next_run_at, schedule_from_request
from cortex.core.scheduler import process_due_schedules
from routes.schedules import router


@pytest.fixture
def tmp_dir():
    d = tempfile.mkdtemp(prefix="scheduler_test_")
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def db(tmp_dir):
    from cortex.state.db import CortexDB

    return CortexDB(tmp_dir / "sched.db")


@pytest.fixture
def schedule_app(tmp_dir):
    from types import SimpleNamespace

    from cortex.state.db import CortexDB

    app = FastAPI()
    cortex_db = CortexDB(tmp_dir / "routes.db")
    app.state.mimosa = SimpleNamespace(cortex_db=cortex_db)
    app.include_router(router)
    yield app, cortex_db
    cortex_db.close()


class TestCronMatching:
    def test_match_star_and_step(self):
        assert match_cron_field(10, "*")
        assert match_cron_field(10, "*/5")
        assert not match_cron_field(11, "*/5")

    def test_match_literal_list(self):
        assert match_cron_field(3, "1,3,5")
        assert not match_cron_field(4, "1,3,5")

    def test_match_range_step(self):
        # 1-5/2 matches 1, 3, 5
        assert match_cron_field(1, "1-5/2")
        assert not match_cron_field(2, "1-5/2")
        assert match_cron_field(3, "1-5/2")
        assert not match_cron_field(4, "1-5/2")
        assert match_cron_field(5, "1-5/2")
        assert not match_cron_field(6, "1-5/2")

    def test_match_list_of_steps(self):
        # 1-3/2,10-12/2 matches 1, 3, 10, 12
        expr = "1-3/2,10-12/2"
        assert match_cron_field(1, expr)
        assert not match_cron_field(2, expr)
        assert match_cron_field(3, expr)
        assert not match_cron_field(4, expr)
        assert match_cron_field(10, expr)
        assert not match_cron_field(11, expr)
        assert match_cron_field(12, expr)

    def test_match_starting_step(self):
        # 5/2 matches 5, 7, 9...
        assert match_cron_field(5, "5/2")
        assert not match_cron_field(6, "5/2")
        assert match_cron_field(7, "5/2")
        assert not match_cron_field(4, "5/2")

    def test_is_cron_match_every_minute(self):
        dt = datetime(2026, 6, 1, 12, 30, 0)
        assert is_cron_match(dt, "* * * * *")

    def test_is_cron_match_specific_minute(self):
        dt = datetime(2026, 6, 1, 9, 0, 0)
        assert is_cron_match(dt, "0 9 * * *")
        assert not is_cron_match(datetime(2026, 6, 1, 9, 1, 0), "0 9 * * *")

    def test_cron_validation(self):
        from cortex.core.cron import validate_cron_expr
        assert validate_cron_expr("* * * * *") is None
        assert validate_cron_expr("1-5/2 * * * *") is None
        assert validate_cron_expr("1-5/2,10-12/3 * * * *") is None
        
        # Invalid values
        assert "Minute value '61' is out of bounds" in validate_cron_expr("61 * * * *")
        assert "Minute step must be > 0" in validate_cron_expr("*/0 * * * *")
        assert "Hour range '25-10' is out of bounds" in validate_cron_expr("* 25-10 * * *")
        assert "range start '5' is greater than end '1'" in validate_cron_expr("5-1 * * * *")
        assert "Invalid syntax in Minute field: 'bad'" in validate_cron_expr("bad * * * *")
        assert "Invalid integer syntax in Minute field" in validate_cron_expr("1-5-10 * * * *")


class TestScheduleTick:
    def test_one_shot_timer_fires_and_deletes(self):
        row = {
            "id": "t1",
            "enabled": 1,
            "cron_expr": None,
            "iterations": 0,
            "max_iterations": None,
            "metadata_json": json.dumps({"schedule_kind": "timer"}),
        }
        schedule = UserSchedule.from_db_row(row)
        action = schedule.evaluate_tick(time.time())
        assert action.should_trigger
        assert action.delete_after

    def test_cron_no_match_reschedules_without_fire(self):
        row = {
            "id": "c1",
            "enabled": 1,
            "cron_expr": "0 9 * * *",
            "iterations": 0,
            "max_iterations": None,
            "metadata_json": "{}",
        }
        # Noon — 9:00 cron should not fire
        noon = datetime(2026, 6, 1, 12, 0, 0).timestamp()
        schedule = UserSchedule.from_db_row(row)
        action = schedule.evaluate_tick(noon)
        assert not action.should_trigger
        assert not action.delete_after
        assert action.next_run is not None
        assert action.iterations == 0

    def test_cron_max_iterations_deletes_without_fire(self):
        row = {
            "id": "c2",
            "enabled": 1,
            "cron_expr": "* * * * *",
            "iterations": 3,
            "max_iterations": 3,
            "metadata_json": "{}",
        }
        schedule = UserSchedule.from_db_row(row)
        action = schedule.evaluate_tick(time.time())
        assert not action.should_trigger
        assert action.delete_after

    def test_every_interval_reschedules(self):
        row = {
            "id": "e1",
            "enabled": 1,
            "cron_expr": None,
            "iterations": 0,
            "max_iterations": None,
            "metadata_json": json.dumps({"schedule_kind": "every", "interval_s": 120}),
        }
        now = 1000.0
        schedule = UserSchedule.from_db_row(row)
        action = schedule.evaluate_tick(now)
        assert action.should_trigger
        assert not action.delete_after
        assert action.next_run == now + 120
        assert action.iterations == 1

    def test_disabled_schedule_skips(self):
        row = {
            "id": "off",
            "enabled": 0,
            "cron_expr": "* * * * *",
            "iterations": 0,
            "metadata_json": "{}",
        }
        schedule = UserSchedule.from_db_row(row)
        action = schedule.evaluate_tick(time.time())
        assert not action.should_trigger
        assert not action.delete_after


class TestCortexDBSchedules:
    def test_add_list_delete_schedule(self, db):
        db.add_schedule({
            "id": "s1",
            "cascade_id": "cascade-a",
            "agent_id": "agent-1",
            "prompt": "ping",
            "title": "Ping",
            "cron_expr": None,
            "max_iterations": None,
            "iterations": 0,
            "next_run": time.time() + 60,
            "created_at": time.time(),
            "cancel_on_wakeup": False,
            "enabled": True,
            "metadata_json": json.dumps({"schedule_kind": "timer"}),
        })
        rows = db.list_schedules("cascade-a")
        assert len(rows) == 1
        assert rows[0]["prompt"] == "ping"
        assert db.get_schedule("s1") is not None
        assert db.delete_schedule("s1")
        assert db.get_schedule("s1") is None

    def test_get_due_schedules_skips_disabled(self, db):
        past = time.time() - 10
        db.add_schedule({
            "id": "due",
            "cascade_id": "c",
            "agent_id": "",
            "prompt": "x",
            "next_run": past,
            "created_at": past,
            "enabled": True,
            "metadata_json": "{}",
        })
        db.add_schedule({
            "id": "off",
            "cascade_id": "c",
            "agent_id": "",
            "prompt": "y",
            "next_run": past,
            "created_at": past,
            "enabled": False,
            "metadata_json": "{}",
        })
        due = db.get_due_schedules(time.time())
        assert [r["id"] for r in due] == ["due"]

    def test_delete_schedules_on_wakeup(self, db):
        db.add_schedule({
            "id": "w1",
            "cascade_id": "sess-1",
            "agent_id": "",
            "prompt": "watch",
            "next_run": time.time() + 999,
            "created_at": time.time(),
            "cancel_on_wakeup": True,
            "enabled": True,
            "metadata_json": "{}",
        })
        db.add_schedule({
            "id": "w2",
            "cascade_id": "sess-1",
            "agent_id": "",
            "prompt": "keep",
            "next_run": time.time() + 999,
            "created_at": time.time(),
            "cancel_on_wakeup": False,
            "enabled": True,
            "metadata_json": "{}",
        })
        n = db.delete_schedules_on_wakeup("sess-1")
        assert n == 1
        assert db.get_schedule("w1") is None
        assert db.get_schedule("w2") is not None


class TestComputeNextRun:
    def test_at_schedule_future(self):
        now = time.time()
        s = UserSchedule(
            id="a1",
            schedule_kind="at",
            run_at=now + 3600,
            enabled=True,
            created_at=now,
        )
        nxt = compute_next_run_at(s, now)
        assert nxt == s.run_at

    def test_every_interval(self):
        now = 1000.0
        s = UserSchedule(
            id="e1",
            schedule_kind="every",
            interval_s=300,
            created_at=now,
            enabled=True,
        )
        nxt = compute_next_run_at(s, now + 10)
        assert nxt == now + 300


@pytest.mark.anyio
async def test_process_due_schedules_fires_one_shot(db):
    trigger = AsyncMock()
    past = time.time() - 1
    db.add_schedule({
        "id": "fire",
        "cascade_id": "c",
        "agent_id": "",
        "prompt": "do it",
        "next_run": past,
        "created_at": past,
        "enabled": True,
        "metadata_json": json.dumps({"schedule_kind": "timer"}),
    })
    fired = await process_due_schedules(db, time.time(), trigger=trigger)
    assert fired == 1
    trigger.assert_awaited_once()
    assert db.get_schedule("fire") is None


def test_schedule_routes_create_list_delete(schedule_app):
    app, _db = schedule_app
    client = TestClient(app)

    create = client.post(
        "/v1/schedules",
        json={
            "type": "task",
            "title": "Morning check",
            "prompt": "Summarize inbox",
            "schedule_kind": "cron",
            "cron_expr": "0 9 * * *",
        },
    )
    assert create.status_code == 200
    created = create.json()["schedule"]
    assert created["title"] == "Morning check"
    assert created["cron_expr"] == "0 9 * * *"

    listed = client.get("/v1/schedules")
    assert listed.status_code == 200
    assert len(listed.json()["schedules"]) == 1

    deleted = client.delete(f"/v1/schedules/{created['id']}")
    assert deleted.status_code == 200
    assert client.get("/v1/schedules").json()["schedules"] == []


def test_schedule_from_request_requires_title_in_route(schedule_app):
    app, _ = schedule_app
    client = TestClient(app)
    r = client.post("/v1/schedules", json={"prompt": "x", "schedule_kind": "cron", "cron_expr": "0 * * * *"})
    assert r.status_code == 400


def test_schedule_toggle_enabled(schedule_app):
    app, db = schedule_app
    client = TestClient(app)
    s = schedule_from_request({
        "title": "T",
        "prompt": "p",
        "schedule_kind": "every",
        "interval_s": 600,
    })
    db.add_schedule(s.to_db_row())

    r = client.put(f"/v1/schedules/{s.id}", json={"enabled": False})
    assert r.status_code == 200
    row = db.get_schedule(s.id)
    assert row["enabled"] == 0


def test_update_cron_schedule_to_every_clears_cron_expr(schedule_app):
    app, db = schedule_app
    client = TestClient(app)
    s = schedule_from_request({
        "title": "T",
        "prompt": "p",
        "schedule_kind": "cron",
        "cron_expr": "0 9 * * *",
    })
    db.add_schedule(s.to_db_row())

    r = client.put(
        f"/v1/schedules/{s.id}",
        json={"schedule_kind": "every", "interval_s": 600},
    )

    assert r.status_code == 200
    updated = r.json()["schedule"]
    assert updated["schedule_kind"] == "every"
    assert updated["cron_expr"] == ""
    row = db.get_schedule(s.id)
    assert row["cron_expr"] is None
