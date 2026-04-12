import json
import os
import atexit
import logging
import threading
from pathlib import Path
from typing import Optional, Dict, Literal

logger = logging.getLogger(__name__)

LOCK_FILENAME = "computer-use.lock"

# Thread-safe tracking of whether this process holds the lock
_state_lock = threading.Lock()
_held_session_id: Optional[str] = None

def get_lock_path() -> Path:
    """Get the path to the computer use lock file."""
    # Ensure ~/.cortex exists
    home_dir = Path.home() / ".cortex"
    home_dir.mkdir(parents=True, exist_ok=True)
    return home_dir / LOCK_FILENAME

def is_process_running(pid: int) -> bool:
    """Check if a process with the given PID is currently running."""
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

def _read_lock() -> Optional[Dict]:
    """Read and parse the lock file. Returns None if invalid or missing."""
    lock_path = get_lock_path()
    if not lock_path.exists():
        return None
    try:
        content = lock_path.read_text()
        data = json.loads(content)
        if "session_id" in data and "pid" in data:
            return data
    except Exception:
        pass
    return None

def check_lock() -> Dict[str, str]:
    """
    Check the status of the lock without acquiring it.
    Returns: {"kind": "free" | "held_by_self" | "blocked", "by": session_id_or_none}
    """
    data = _read_lock()
    if not data:
        return {"kind": "free"}
    
    global _held_session_id
    if _held_session_id and data.get("pid") == os.getpid() and data.get("session_id") == _held_session_id:
        return {"kind": "held_by_self", "by": data.get("session_id")}
        
    if is_process_running(data.get("pid")):
        return {"kind": "blocked", "by": data.get("session_id")}
        
    # Stale lock
    try:
        get_lock_path().unlink(missing_ok=True)
    except OSError:
        pass
    
    return {"kind": "free"}

def try_create_exclusive(lock_data: Dict) -> bool:
    """Try to create the lock file using O_EXCL to ensure atomicity."""
    lock_path = get_lock_path()
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, 'w') as f:
            json.dump(lock_data, f)
        return True
    except FileExistsError:
        return False
    except OSError as e:
        logger.warning("Error creating lock file: %s", e)
        return False

def acquire_lock(session_id: str) -> bool:
    """
    Try to acquire the computer-use lock.
    Returns True if successfully acquired (or already held by this session), False if blocked by another active session.
    """
    global _held_session_id
    lock_path = get_lock_path()
    
    lock_data = {
        "session_id": session_id,
        "pid": os.getpid(),
    }
    
    with _state_lock:
        # Try fresh creation
        if try_create_exclusive(lock_data):
            _held_session_id = session_id
            return True
            
        existing = _read_lock()
        
        # Corrupt or unparseable lock - treat as stale
        if not existing:
            lock_path.unlink(missing_ok=True)
            if try_create_exclusive(lock_data):
                _held_session_id = session_id
                return True
            return False
            
        # Check if we already hold it
        if existing.get("pid") == os.getpid() and existing.get("session_id") == session_id:
            _held_session_id = session_id
            return True
            
        # Another session holds it and is alive (even if in same process)
        if is_process_running(existing.get("pid")):
            return False
            
        # Stale lock - recover
        logger.debug("Recovering stale computer-use lock from session %s (PID %s)",
                      existing.get('session_id'), existing.get('pid'))
        lock_path.unlink(missing_ok=True)
        if try_create_exclusive(lock_data):
            _held_session_id = session_id
            return True
            
        return False

def release_lock(session_id: str) -> bool:
    """
    Release the lock if it's held by the specified session.
    Returns True if a lock was successfully released.
    """
    global _held_session_id
    
    with _state_lock:
        existing = _read_lock()
        if not existing:
            if _held_session_id == session_id:
                _held_session_id = None
            return False
            
        # Only release if we actually own it
        if existing.get("pid") == os.getpid() and existing.get("session_id") == session_id:
            try:
                get_lock_path().unlink(missing_ok=True)
                if _held_session_id == session_id:
                    _held_session_id = None
                return True
            except OSError:
                pass
                
        return False

def is_lock_held_by_session(session_id: str) -> bool:
    """Return True if this process holds the lock for the given session_id."""
    with _state_lock:
        if _held_session_id == session_id:
            return True
        return False

# Ensure lock is released when the process exits normally
@atexit.register
def _cleanup_lock_at_exit():
    global _held_session_id
    if _held_session_id:
        release_lock(_held_session_id)
