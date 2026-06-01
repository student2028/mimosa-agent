"""
Production-grade tests for SessionManager index persistence, concurrency, and lifecycle.

Updated to verify SQLite-backed persistence (migrated from JSON).
"""
import os
import sqlite3
import threading
import time

import pytest
from cortex.state.db import CortexDB
from cortex.state.session import SessionManager, CascadeRunState


@pytest.fixture
def temp_checkpoint_dir(tmp_path):
    """Provide a temporary directory for session checkpoints."""
    return str(tmp_path)


def _read_db_sessions(db_path: str) -> dict[str, dict]:
    """Read sessions from the main CortexDB for assertion purposes."""
    if not os.path.exists(db_path):
        return {}
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM sessions").fetchall()
    conn.close()
    return {r["cascade_id"]: dict(r) for r in rows}


def test_sessions_use_main_db_not_checkpoints_subdir(tmp_path):
    """Production layout: DB at .cortex/cortex.db, checkpoints/ for JSON only."""
    main_db_path = tmp_path / "cortex.db"
    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint_dir.mkdir()

    db = CortexDB(str(main_db_path))
    sm = SessionManager(db=db, checkpoint_dir=str(checkpoint_dir))
    sm.create_session("prod-like", agent_id="agent_a")

    assert main_db_path.exists()
    assert not (checkpoint_dir / "cortex.db").exists()
    sessions = {s["cascade_id"] for s in db.list_sessions()}
    assert "prod-like" in sessions


def test_session_creation_and_persistence(temp_checkpoint_dir):
    db = CortexDB(os.path.join(temp_checkpoint_dir, "cortex.db"))
    sm = SessionManager(db=db, checkpoint_dir=temp_checkpoint_dir)

    # Create new session
    session = sm.create_session("sess1", agent_id="agent_a")
    assert session.cascade_id == "sess1"
    assert session.agent_id == "agent_a"

    # Verify DB created and data persisted
    db_path = os.path.join(temp_checkpoint_dir, "cortex.db")
    assert os.path.exists(db_path)
    data = _read_db_sessions(os.path.join(temp_checkpoint_dir, "cortex.db"))
    assert "sess1" in data
    assert data["sess1"]["agent_id"] == "agent_a"


def test_session_deletion_removes_from_index(temp_checkpoint_dir):
    db = CortexDB(os.path.join(temp_checkpoint_dir, "cortex.db"))
    sm = SessionManager(db=db, checkpoint_dir=temp_checkpoint_dir)
    sm.create_session("sess1")
    sm.create_session("sess2")

    # Delete sess1
    assert sm.delete_session("sess1") is True
    assert "sess1" not in sm._sessions

    # Verify DB updated
    data = _read_db_sessions(os.path.join(temp_checkpoint_dir, "cortex.db"))
    assert "sess1" not in data
    assert "sess2" in data


def test_cleanup_stale_sessions_removes_from_index(temp_checkpoint_dir):
    db = CortexDB(os.path.join(temp_checkpoint_dir, "cortex.db"))
    sm = SessionManager(db=db, checkpoint_dir=temp_checkpoint_dir)
    sm.create_session("sess1")
    sm.create_session("sess2")

    # Force sess1 to appear very old
    sm._sessions["sess1"].last_active = time.time() - 10000

    # Cleanup with 1 hour threshold (3600s)
    removed_count = sm.cleanup_stale(max_idle_seconds=3600)
    assert removed_count == 1

    assert "sess1" not in sm._sessions
    assert "sess2" in sm._sessions

    # Verify DB matches
    data = _read_db_sessions(os.path.join(temp_checkpoint_dir, "cortex.db"))
    assert "sess1" not in data


def test_max_sessions_eviction(temp_checkpoint_dir):
    # Set max_sessions to 2
    db = CortexDB(os.path.join(temp_checkpoint_dir, "cortex.db"))
    sm = SessionManager(db=db, max_sessions=2, checkpoint_dir=temp_checkpoint_dir)

    sm.create_session("s1")
    time.sleep(0.01)  # Ensure different last_active times
    sm.create_session("s2")
    time.sleep(0.01)

    # Creating a 3rd session should evict s1 (the oldest idle)
    sm.create_session("s3")

    assert "s1" not in sm._sessions
    assert "s2" in sm._sessions
    assert "s3" in sm._sessions

    # Verify DB matches memory (eviction must remove from index)
    data = _read_db_sessions(os.path.join(temp_checkpoint_dir, "cortex.db"))
    assert "s1" not in data
    assert "s3" in data


def test_concurrent_session_creation(temp_checkpoint_dir):
    db = CortexDB(os.path.join(temp_checkpoint_dir, "cortex.db"))
    sm = SessionManager(db=db, checkpoint_dir=temp_checkpoint_dir, max_sessions=500)

    exceptions = []

    def worker(worker_id):
        try:
            for i in range(20):
                sm.create_session(f"w{worker_id}_s{i}")
        except Exception as e:
            exceptions.append(e)

    # Launch 10 threads
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not exceptions, f"Exceptions occurred during concurrent creation: {exceptions}"
    assert sm.total_count == 200

    # Verify DB contains all 200 sessions
    data = _read_db_sessions(os.path.join(temp_checkpoint_dir, "cortex.db"))
    assert len(data) == 200


def test_get_or_create_binds_agent_id(temp_checkpoint_dir):
    db = CortexDB(os.path.join(temp_checkpoint_dir, "cortex.db"))
    sm = SessionManager(db=db, checkpoint_dir=temp_checkpoint_dir)

    # Create without agent_id
    sm.create_session("sess1")
    assert sm.get_session("sess1").agent_id == ""

    # get_or_create should bind the new agent_id
    sm.get_or_create("sess1", agent_id="new_agent")
    assert sm.get_session("sess1").agent_id == "new_agent"

    # Subsequent calls should NOT overwrite the first bound agent_id
    sm.get_or_create("sess1", agent_id="malicious_agent")
    assert sm.get_session("sess1").agent_id == "new_agent"

    # Verify persistence
    data = _read_db_sessions(os.path.join(temp_checkpoint_dir, "cortex.db"))
    assert data["sess1"]["agent_id"] == "new_agent"
