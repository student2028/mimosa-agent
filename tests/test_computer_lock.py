import os
import json
from pathlib import Path
import pytest
from unittest.mock import patch, MagicMock

from cortex.tools import computer_lock

@pytest.fixture
def clean_lock():
    # Make sure we start with no lock
    try:
        computer_lock.get_lock_path().unlink(missing_ok=True)
    except Exception:
        pass
    computer_lock._held_by_this_process = False
    yield
    # Cleanup after test
    try:
        computer_lock.get_lock_path().unlink(missing_ok=True)
    except Exception:
        pass
    computer_lock._held_by_this_process = False


def test_acquire_and_release(clean_lock):
    session_id = "test-session-1"
    
    # Should acquire lock successfully
    assert computer_lock.acquire_lock(session_id) is True
    assert computer_lock.is_lock_held_locally() is True
    
    # Check lock status
    status = computer_lock.check_lock()
    assert status["kind"] == "held_by_self"
    assert status["by"] == session_id
    
    # Should release lock successfully
    assert computer_lock.release_lock(session_id) is True
    assert computer_lock.is_lock_held_locally() is False
    
    # Lock status should be free now
    assert computer_lock.check_lock()["kind"] == "free"


def test_acquire_reentrant(clean_lock):
    session_id = "test-session-2"
    
    # Acquire first time
    assert computer_lock.acquire_lock(session_id) is True
    
    # Acquire second time (re-entrant)
    assert computer_lock.acquire_lock(session_id) is True
    assert computer_lock.is_lock_held_locally() is True


def test_blocked_by_other_process(clean_lock, monkeypatch):
    # Manually write a lock file pretending to be another alive process
    lock_path = computer_lock.get_lock_path()
    lock_data = {"session_id": "other-session", "pid": 999999}
    lock_path.write_text(json.dumps(lock_data))
    
    # Mock is_process_running to return True (pretend PID 999999 is alive)
    monkeypatch.setattr(computer_lock, "is_process_running", lambda pid: True)
    
    # Check lock status
    status = computer_lock.check_lock()
    assert status["kind"] == "blocked"
    assert status["by"] == "other-session"
    
    # Attempt to acquire should fail
    assert computer_lock.acquire_lock("my-session") is False
    assert computer_lock.is_lock_held_locally() is False


def test_recover_stale_lock(clean_lock, monkeypatch):
    # Manually write a lock file pretending to be another DEAD process
    lock_path = computer_lock.get_lock_path()
    lock_data = {"session_id": "dead-session", "pid": 999999}
    lock_path.write_text(json.dumps(lock_data))
    
    # Mock is_process_running to return False (pretend PID 999999 is dead)
    monkeypatch.setattr(computer_lock, "is_process_running", lambda pid: False)
    
    # Check lock status - should recover and return free
    status = computer_lock.check_lock()
    assert status["kind"] == "free"
    
    # The read operation during check_lock should have unlinked it
    # Let's recreate to test acquire recovery
    lock_path.write_text(json.dumps(lock_data))
    
    # Attempt to acquire should succeed (it unlinks stale lock and creates its own)
    assert computer_lock.acquire_lock("my-session") is True
    assert computer_lock.is_lock_held_locally() is True
    
    # Verify file content
    content = json.loads(lock_path.read_text())
    assert content["session_id"] == "my-session"
    assert content["pid"] == os.getpid()
