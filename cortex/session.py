"""
Session management for concurrent Cascade conversations.

Architecture based on the CascadeManager (internal):

    CascadeManager (Go)          →  SessionManager (Python)
    ├── CascadeRunState           →  CascadeRunState enum
    ├── map[id]*CascadeSession    →  dict[str, CascadeSession]
    ├── sync.Mutex                →  threading.Lock
    └── sync.WaitGroup            →  (not needed, sessions are independent)

Each CascadeSession holds:
    - cascade_id (unique identifier)
    - state machine (IDLE → RUNNING → BUSY → CANCELING)
    - executor (CascadeExecutor instance, reused across turns)
    - trajectory (CortexTrajectory, persists across turns)
    - config (CascadeConfig)
    - message history (for UI restoration)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum

from typing import Any

logger = logging.getLogger(__name__)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# State Machine (from Cortex CascadeRunState)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class CascadeRunState(str, Enum):
    """
    Cascade session state machine.

    Transitions (from core engine internal design):
        IDLE → RUNNING      (user sends message)
        RUNNING → BUSY      (tool executing)
        BUSY → RUNNING      (tool finished)
        RUNNING → CANCELING (user cancels)
        CANCELING → IDLE    (cancel complete)
        RUNNING → IDLE      (finished / terminated)
    """
    IDLE = "idle"
    RUNNING = "running"
    BUSY = "busy"
    CANCELING = "canceling"

    def can_transition_to(self, target: CascadeRunState) -> bool:
        """Check if transition is valid."""
        return target in _VALID_TRANSITIONS.get(self, set())


_VALID_TRANSITIONS: dict[CascadeRunState, set[CascadeRunState]] = {
    CascadeRunState.IDLE: {CascadeRunState.RUNNING},
    CascadeRunState.RUNNING: {
        CascadeRunState.BUSY,
        CascadeRunState.CANCELING,
        CascadeRunState.IDLE,
    },
    CascadeRunState.BUSY: {
        CascadeRunState.RUNNING,
        CascadeRunState.CANCELING,
    },
    CascadeRunState.CANCELING: {CascadeRunState.IDLE},
}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CascadeSession
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@dataclass
class CascadeSession:
    """
    A single Cascade conversation session.

    Holds the complete state for one conversation, including the
    executor, trajectory, config, and message history. Equivalent
    to the per-session state managed by CascadeManager.
    """
    cascade_id: str
    state: CascadeRunState = CascadeRunState.IDLE
    created_at: float = field(default_factory=time.time)
    last_active: float = field(default_factory=time.time)

    # ── Core state (persists across turns) ──
    executor: Any = None          # CascadeExecutor (lazy-created)
    trajectory: Any = None        # CortexTrajectory (persists)
    config: Any = None            # CascadeConfig
    history: list[dict] = field(default_factory=list)  # UI message history
    all_steps: list = field(default_factory=list)       # Accumulated steps across all turns

    # ── SSE event buffer for reconnection ──
    _event_buffer: list = field(default_factory=list)   # [(etype, edata), ...]
    _buffer_done: bool = False
    _buffer_condition: threading.Condition = field(default_factory=lambda: threading.Condition())

    # ── Metadata ──
    title: str = ""               # Auto-generated or user-set title
    mode: str = "code"            # Current mode (ask/plan/code)
    model: str = ""               # Current model
    turn_count: int = 0           # Number of user turns
    agent_id: str = ""            # Bound Agent Profile ID (empty = default)
    runtime_context: dict[str, Any] = field(default_factory=dict)  # request-scoped runner context for crash recovery

    # ── Cancellation ──
    _cancel_event: threading.Event = field(
        default_factory=threading.Event
    )
    child_executors: list = field(default_factory=list)
    active_runner_task: asyncio.Task[Any] | Any | None = None

    def register_child_executor(self, executor) -> None:
        """Register a subagent executor so it can be cancelled if the parent is cancelled."""
        if executor not in self.child_executors:
            self.child_executors.append(executor)

    def unregister_child_executor(self, executor) -> None:
        if executor in self.child_executors:
            self.child_executors.remove(executor)

    def touch(self) -> None:
        """Update last_active timestamp."""
        self.last_active = time.time()

    def transition_to(self, target: CascadeRunState) -> bool:
        """
        Attempt state transition. Returns True if successful.
        Thread-safe: caller must hold the session lock.
        """
        if self.state.can_transition_to(target):
            old = self.state
            self.state = target
            self.touch()
            logger.debug(
                f"Session {self.cascade_id[:8]}: {old.value} → {target.value}"
            )
            return True
        logger.warning(
            f"Session {self.cascade_id[:8]}: "
            f"invalid transition {self.state.value} → {target.value}"
        )
        return False

    def request_cancel(self) -> None:
        """Request cancellation (non-blocking)."""
        self._cancel_event.set()

    @property
    def is_cancel_requested(self) -> bool:
        return self._cancel_event.is_set()

    def clear_cancel(self) -> None:
        self._cancel_event.clear()

    def idle_seconds(self) -> float:
        """Seconds since last activity."""
        return time.time() - self.last_active

    def append_steps(self, steps: list) -> None:
        """Append steps from a completed executor turn to the accumulated list."""
        self.all_steps.extend(steps)

    def push_event(self, etype: str, edata) -> None:
        """Push an SSE event to the buffer and notify waiting consumers."""
        with self._buffer_condition:
            self._event_buffer.append((etype, edata))
            if etype == "done":
                self._buffer_done = True
            self._buffer_condition.notify_all()

    def start_new_turn_buffer(self) -> None:
        """Reset the event buffer for a new turn."""
        with self._buffer_condition:
            self._event_buffer = []
            self._buffer_done = False
            self._buffer_condition.notify_all()

    def iter_events(self, start_index: int = 0) -> Any:
        """Yield events from start_index, blocking if needed until done."""
        idx = start_index
        while True:
            # Collect a batch of events while holding the lock
            with self._buffer_condition:
                while idx >= len(self._event_buffer) and not self._buffer_done:
                    self._buffer_condition.wait(timeout=0.2)
                # Snapshot the new events
                batch = self._event_buffer[idx:]
                idx += len(batch)
                done = self._buffer_done and idx >= len(self._event_buffer)

            # Yield OUTSIDE the lock so push_event isn't blocked
            for event in batch:
                yield event

            if done:
                return

    def buffer_status(self) -> tuple[int, bool]:
        """Thread-safe access to buffer size and done flag."""
        with self._buffer_condition:
            return len(self._event_buffer), self._buffer_done

    def get_buffered_events(
        self, start_index: int = 0
    ) -> tuple[list[tuple[str, Any]], int, bool]:
        """Thread-safe snapshot of buffered events starting from start_index."""
        with self._buffer_condition:
            batch = self._event_buffer[start_index:]
            next_index = start_index + len(batch)
            done = self._buffer_done and next_index >= len(self._event_buffer)
            return batch, next_index, done

    async def aiter_events(self, start_index: int = 0, poll_interval: float = 0.2) -> Any:
        """Async event iterator for SSE resume without worker-thread bridging."""
        idx = start_index
        while True:
            batch, idx, done = self.get_buffered_events(idx)
            for event in batch:
                yield event
            if done:
                return
            await asyncio.sleep(poll_interval)

    def to_summary(self) -> dict:
        """Return a lightweight summary for listing."""
        return {
            "cascade_id": self.cascade_id,
            "state": self.state.value,
            "title": self.title or f"Cascade {self.cascade_id[:8]}",
            "mode": self.mode,
            "model": self.model,
            "turn_count": self.turn_count,
            "agent_id": self.agent_id,
            "created_at": self.created_at,
            "last_active": self.last_active,
            "idle_seconds": round(self.idle_seconds(), 1),
        }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# SessionManager (corresponds to Cortex CascadeManager)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class SessionManager:
    """
    Manage multiple concurrent Cascade sessions.

    Thread-safe. Multiple sessions can be RUNNING simultaneously,
    each with its own executor, trajectory, and context.

    Corresponds to the CascadeManager which uses sync.Mutex
    for concurrency control and maintains a map of cascade sessions.
    """

    def __init__(self, max_sessions: int = 50, checkpoint_dir: str = "") -> None:
        self._sessions: dict[str, CascadeSession] = {}
        self._lock = threading.Lock()           # Protects _sessions dict
        self._max_sessions = max_sessions
        self._checkpoint_dir = checkpoint_dir
        self._db: Any = None  # CortexDB (lazy init)

        # Initialize persistence
        if checkpoint_dir:
            self._init_db()

    # ── Session Index Persistence (SQLite-backed) ──

    def _init_db(self) -> None:
        """Initialize SQLite-backed session index, auto-importing legacy JSON."""
        if not self._checkpoint_dir:
            return
        try:
            from cortex.db import CortexDB
            db_path = os.path.join(self._checkpoint_dir, "cortex.db")
            self._db = CortexDB(db_path)

            # Auto-import from legacy session_index.json (one-time migration)
            legacy_path = os.path.join(self._checkpoint_dir, "session_index.json")
            if os.path.exists(legacy_path):
                try:
                    with open(legacy_path, "r", encoding="utf-8") as f:
                        legacy_index = json.load(f)
                    if isinstance(legacy_index, dict) and legacy_index:
                        imported = self._db.import_session_index(legacy_index)
                        if imported > 0:
                            logger.info(
                                "Migrated %d sessions from legacy JSON to SQLite",
                                imported,
                            )
                            # Rename old file so migration doesn't repeat
                            os.rename(legacy_path, legacy_path + ".migrated")
                except (OSError, json.JSONDecodeError, ValueError) as e:
                    logger.warning("Legacy session index migration failed: %s", e)

            count = self._db.session_count()
            if count > 0:
                logger.info("Loaded session index from SQLite: %d session(s)", count)
        except (OSError, ImportError) as e:
            logger.warning("Failed to initialize session DB: %s", e)
            self._db = None

    def _save_session_index(self) -> None:
        """Persist a session's metadata to SQLite.

        This is a no-op if no checkpoint_dir was configured.
        Individual session updates are immediate (no batch flush needed).
        """
        pass  # Writes happen inline via _update_index_entry

    def _update_index_entry(self, session: CascadeSession) -> None:
        """Persist session metadata to SQLite. Caller MUST hold self._lock."""
        if self._db is None:
            return
        try:
            self._db.upsert_session(session.cascade_id, {
                "title": session.title or f"Cascade {session.cascade_id[:8]}",
                "mode": session.mode,
                "model": session.model,
                "turn_count": session.turn_count,
                "agent_id": session.agent_id,
                "execution_context": session.runtime_context,
                "created_at": session.created_at,
                "last_active": session.last_active,
            })
        except (OSError, TypeError, ValueError) as e:
            logger.warning("Failed to persist session %s: %s", session.cascade_id[:8], e)

    def persist_session(self, session: CascadeSession) -> None:
        """Persist the latest session metadata outside of state transitions."""
        with self._lock:
            if session.cascade_id not in self._sessions:
                self._sessions[session.cascade_id] = session
            self._update_index_entry(session)
        self._save_session_index()

    def _remove_index_entry(self, cascade_id: str) -> None:
        """Remove session from SQLite index. Caller MUST hold self._lock."""
        if self._db is None:
            return
        try:
            self._db.delete_session(cascade_id)
        except (OSError, TypeError, ValueError) as e:
            logger.warning("Failed to delete session %s: %s", cascade_id[:8], e)

    def _try_restore_from_checkpoint(self, cascade_id: str) -> CascadeSession | None:
        """
        Try to restore a session from a checkpoint file (lazy load).

        Only loads the trajectory data; the executor will be rebuilt
        on the next message (as usual in _worker).
        """
        if not self._checkpoint_dir:
            return None

        checkpoint_path = os.path.join(
            self._checkpoint_dir, f"checkpoint_{cascade_id}.json"
        )
        if not os.path.exists(checkpoint_path):
            return None

        try:
            from cortex.trajectory import CortexTrajectory
            trajectory = CortexTrajectory.load_checkpoint(checkpoint_path)

            # Recover metadata from DB if available
            meta = self._db.get_session(cascade_id) if self._db else {}
            meta = meta or {}
            raw_context = meta.get("execution_context", {})
            if isinstance(raw_context, str):
                try:
                    runtime_context = json.loads(raw_context) if raw_context else {}
                except json.JSONDecodeError:
                    runtime_context = {}
            elif isinstance(raw_context, dict):
                runtime_context = raw_context
            else:
                runtime_context = {}

            session = CascadeSession(
                cascade_id=cascade_id,
                mode=meta.get("mode", "code"),
                model=meta.get("model", ""),
                turn_count=meta.get("turn_count", len([
                    s for s in trajectory.steps
                    if s.step_type.value == "user_input"
                ])),
                title=meta.get("title", ""),
                agent_id=meta.get("agent_id", ""),
                runtime_context=runtime_context,
                created_at=meta.get("created_at", trajectory.created_at),
                last_active=meta.get("last_active", trajectory.created_at),
            )
            session.trajectory = trajectory

            with self._lock:
                if cascade_id in self._sessions:
                    return self._sessions[cascade_id]
                self._sessions[cascade_id] = session
            logger.info(
                f"Restored session {cascade_id[:8]} from checkpoint "
                f"({len(trajectory)} steps)"
            )
            return session

        except (OSError, json.JSONDecodeError, KeyError, ValueError) as e:
            logger.warning(f"Failed to restore session {cascade_id[:8]}: {e}")
            return None

    # ── Create ──

    def create_session(
        self,
        cascade_id: str | None = None,
        mode: str = "code",
        model: str = "",
        config: Any = None,
        agent_id: str = "",
    ) -> CascadeSession:
        """
        Create a new Cascade session.

        Returns the session with a unique cascade_id.
        If cascade_id exists, returns the existing session.
        """
        if not cascade_id:
            cascade_id = uuid.uuid4().hex[:16]

        created_new = False
        with self._lock:
            # Return existing if found
            if cascade_id in self._sessions:
                session = self._sessions[cascade_id]
                session.touch()
                # Bind agent_id if not already set
                if agent_id and not session.agent_id:
                    session.agent_id = agent_id
                    self._update_index_entry(session)
                    # Need to save index for the binding update
                    created_new = True  # reuse flag to trigger save
            else:
                # Enforce max sessions
                if len(self._sessions) >= self._max_sessions:
                    self._evict_oldest_idle()

                session = CascadeSession(
                    cascade_id=cascade_id,
                    mode=mode,
                    model=model,
                    config=config,
                    agent_id=agent_id,
                )
                self._sessions[cascade_id] = session
                self._update_index_entry(session)
                created_new = True
                logger.info(
                    f"Session created: {cascade_id[:8]} "
                    f"(total: {len(self._sessions)})"
                )

        # Disk I/O outside lock
        if created_new:
            self._save_session_index()
        return session

    # ── Read ──

    def get_session(self, cascade_id: str) -> CascadeSession | None:
        """Get session by cascade_id. Returns None if not found."""
        with self._lock:
            session = self._sessions.get(cascade_id)
            if session:
                session.touch()
            return session

    def get_or_create(
        self,
        cascade_id: str,
        mode: str = "code",
        model: str = "",
        config: Any = None,
        agent_id: str = "",
    ) -> CascadeSession:
        """
        Get existing session, restore from checkpoint, or create new.

        Lazy restore: if session is not in memory but has a checkpoint
        on disk, restore it automatically.
        """
        needs_save = False
        with self._lock:
            session = self._sessions.get(cascade_id)
            if session:
                session.touch()
                if agent_id and not session.agent_id:
                    session.agent_id = agent_id
                    self._update_index_entry(session)
                    needs_save = True
        if session:
            if needs_save:
                self._save_session_index()
            return session

        session = self._try_restore_from_checkpoint(cascade_id)
        if session:
            if agent_id and not session.agent_id:
                with self._lock:
                    session.agent_id = agent_id
                    self._update_index_entry(session)
                self._save_session_index()
            return session

        return self.create_session(cascade_id, mode, model, config, agent_id=agent_id)

    def list_sessions(self) -> list[dict]:
        """
        List all sessions (in-memory + persisted DB), sorted by last_active desc.

        Returns in-memory session summaries merged with DB entries for
        sessions not yet loaded (lazy restore candidates).
        """
        with self._lock:
            summaries = {s.cascade_id: s.to_summary() for s in self._sessions.values()}

        # Merge DB entries for sessions not in memory
        if self._db is not None:
            try:
                for meta in self._db.list_sessions():
                    cid = meta["cascade_id"]
                    if cid not in summaries:
                        summaries[cid] = {
                            "cascade_id": cid,
                            "state": "persisted",  # Not loaded yet
                            "title": meta.get("title", f"Cascade {cid[:8]}"),
                            "mode": meta.get("mode", "code"),
                            "model": meta.get("model", ""),
                            "turn_count": meta.get("turn_count", 0),
                            "agent_id": meta.get("agent_id", ""),
                            "created_at": meta.get("created_at", 0),
                            "last_active": meta.get("last_active", 0),
                            "idle_seconds": 0,
                        }
            except (OSError, TypeError, ValueError) as e:
                logger.warning("Failed to list sessions from DB: %s", e)

        result = list(summaries.values())
        result.sort(key=lambda x: x.get("last_active", 0), reverse=True)
        return result

    @property
    def active_count(self) -> int:
        """Number of currently RUNNING or BUSY sessions."""
        with self._lock:
            return sum(
                1 for s in self._sessions.values()
                if s.state in (CascadeRunState.RUNNING, CascadeRunState.BUSY)
            )

    @property
    def total_count(self) -> int:
        with self._lock:
            return len(self._sessions)

    # ── Update ──

    def start_session(self, cascade_id: str) -> bool:
        """Transition session to RUNNING state."""
        with self._lock:
            session = self._sessions.get(cascade_id)
            if not session:
                return False
            session.clear_cancel()
            return session.transition_to(CascadeRunState.RUNNING)

    def finish_session(self, cascade_id: str) -> bool:
        """Transition session back to IDLE (completed or terminated)."""
        with self._lock:
            session = self._sessions.get(cascade_id)
            if not session:
                return False
            result = session.transition_to(CascadeRunState.IDLE)
            if result:
                self._update_index_entry(session)
        if result:
            self._save_session_index()  # Disk I/O outside lock
        return result

    # ── Cancel ──

    def cancel_session(self, cascade_id: str) -> bool:
        """
        Request cancellation of a running session.

        Sets cancel flag, transitions to CANCELING state, and actively
        interrupts the executor and any running terminal commands.
        """
        with self._lock:
            session = self._sessions.get(cascade_id)
            if not session:
                return False
            if session.state in (
                CascadeRunState.RUNNING, CascadeRunState.BUSY
            ):
                session.request_cancel()
                session.transition_to(CascadeRunState.CANCELING)
                active_task = session.active_runner_task
                if active_task and not active_task.done():
                    try:
                        active_task.cancel()
                    except Exception as e:
                        logger.warning(f"Error cancelling runner task: {e}")
                # Actually cancel the executor so the engine loop breaks
                executors_to_cancel = list(session.child_executors)
                if session.executor:
                    executors_to_cancel.append(session.executor)
                    
                for exc in executors_to_cancel:
                    try:
                        exc.cancel()
                        # Also interrupt any running PTY command (send Ctrl-C)
                        terminal = getattr(exc, '_terminal', None)
                        if terminal and hasattr(terminal, 'interrupt'):
                            terminal.interrupt()
                    except Exception as e:
                        logger.warning(f"Error cancelling executor: {e}")
                        
                logger.info(
                    "Session %s: cancel requested (runner_task=%s, executor + terminal + %d children)",
                    cascade_id[:8],
                    bool(active_task),
                    len(session.child_executors),
                )
                return True
            return False

    # ── Delete ──

    def delete_session(self, cascade_id: str) -> bool:
        """Remove a session completely."""
        with self._lock:
            session = self._sessions.pop(cascade_id, None)
            if session:
                if session.state in (
                    CascadeRunState.RUNNING, CascadeRunState.BUSY
                ):
                    session.request_cancel()
                self._remove_index_entry(cascade_id)
                logger.info(
                    f"Session deleted: {cascade_id[:8]} "
                    f"(remaining: {len(self._sessions)})"
                )
        if session:
            self._save_session_index()
            return True
        return False

    # ── Cleanup ──

    def cleanup_stale(self, max_idle_seconds: float = 3600) -> int:
        """
        Remove sessions idle for longer than max_idle_seconds.
        Only removes IDLE sessions (not running ones).
        Returns number of sessions removed.
        """
        to_remove = []
        with self._lock:
            for cid, session in self._sessions.items():
                if (
                    session.state == CascadeRunState.IDLE
                    and session.idle_seconds() > max_idle_seconds
                ):
                    to_remove.append(cid)
            for cid in to_remove:
                self._sessions.pop(cid, None)
                self._remove_index_entry(cid)

        if to_remove:
            self._save_session_index()  # Disk I/O outside lock
            logger.info(
                f"Cleaned up {len(to_remove)} stale sessions "
                f"(remaining: {self.total_count})"
            )
        return len(to_remove)

    def _evict_oldest_idle(self) -> None:
        """Evict the oldest idle session to make room. Must hold lock."""
        idle_sessions = [
            (cid, s) for cid, s in self._sessions.items()
            if s.state == CascadeRunState.IDLE
        ]
        if not idle_sessions:
            logger.warning("Cannot evict: no idle sessions")
            return
        idle_sessions.sort(key=lambda x: x[1].last_active)
        oldest_id = idle_sessions[0][0]
        self._sessions.pop(oldest_id, None)
        self._remove_index_entry(oldest_id)
        # Note: caller (create_session) will call _save_session_index later
        logger.info(f"Evicted oldest idle session: {oldest_id[:8]}")


# ── Module-level singleton ──

_global_manager: SessionManager | None = None
_manager_lock = threading.Lock()


def get_session_manager(checkpoint_dir: str = "") -> SessionManager:
    """Get or create the global SessionManager singleton.

    If the singleton already exists and *checkpoint_dir* differs from the one
    it was created with, a warning is logged (the original dir is kept).
    """
    global _global_manager
    if _global_manager is None:
        with _manager_lock:
            if _global_manager is None:
                if not checkpoint_dir:
                    from pathlib import Path
                    default_dir = str(Path.cwd() / ".cortex" / "checkpoints")
                else:
                    default_dir = checkpoint_dir
                _global_manager = SessionManager(checkpoint_dir=default_dir)
                logger.info("Global SessionManager initialized (checkpoint_dir=%s)", default_dir)
    elif checkpoint_dir and checkpoint_dir != _global_manager._checkpoint_dir:
        logger.warning(
            "get_session_manager called with checkpoint_dir=%r but singleton "
            "already uses %r — keeping original",
            checkpoint_dir,
            _global_manager._checkpoint_dir,
        )
    return _global_manager
