"""AFCP TaskBoard protocol tests."""

import json
import tempfile

from afcp.protocol import TaskBoard


def test_reclaim_stale_claimed_tasks_disabled_when_zero():
    with tempfile.TemporaryDirectory() as d:
        board = TaskBoard(d)
        tid = board.create_task("a", "claw-code", {"instruction": "x"})
        board.claim_task("claw-code", "w1")
        assert board.reclaim_stale_claimed_tasks(0) == 0
        board.read_task(tid, "claimed")


def test_reclaim_stale_claimed_moves_to_inbox():
    with tempfile.TemporaryDirectory() as d:
        board = TaskBoard(d)
        tid = board.create_task("a", "claw-code", {"instruction": "x"})
        board.claim_task("claw-code", "w1")
        path = board._task_json_path(tid, "claimed")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        # Force claim time to be old (age logic prefers claimed_at over mtime)
        data["claimed_at"] = "2000-01-01T00:00:00+00:00"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        assert board.reclaim_stale_claimed_tasks(3600) == 1
        data = board.read_task(tid, "inbox")
        assert data["status"] == "pending"
        assert "Reclaimed stale claim" in data["history_log"][-1]


def test_claimed_at_written_on_claim():
    with tempfile.TemporaryDirectory() as d:
        board = TaskBoard(d)
        tid = board.create_task("a", "claw-code", {"instruction": "x"})
        board.claim_task("claw-code", "w1")
        data = board.read_task(tid, "claimed")
        assert "claimed_at" in data
