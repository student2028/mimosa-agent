"""
In-memory ACP session store with TTL eviction, rate limiting, and run-id tracking.
Ported from moltbot's session.ts (createInMemorySessionStore).
"""

from __future__ import annotations

import time
import uuid
import logging
from dataclasses import dataclass, field
from typing import Dict, Optional

logger = logging.getLogger("cortex.acp.session")

DEFAULT_MAX_SESSIONS = 5_000
DEFAULT_IDLE_TTL_S = 24 * 3600  # 24h


@dataclass
class AcpSession:
    session_id: str
    cascade_id: str  # maps to Gateway sessionKey / Cortex cascade_id
    cwd: str
    created_at: float = field(default_factory=time.time)
    last_touched_at: float = field(default_factory=time.time)
    active_run_id: Optional[str] = None

    def touch(self):
        self.last_touched_at = time.time()


class SessionCreateRateLimiter:
    """Fixed-window rate limiter (ported from moltbot's FixedWindowRateLimiter)."""

    def __init__(self, max_requests: int = 120, window_s: float = 10.0):
        self.max_requests = max(1, max_requests)
        self.window_s = max(1.0, window_s)
        self._window_start: float = 0.0
        self._count: int = 0

    def consume(self) -> bool:
        now = time.time()
        if now - self._window_start >= self.window_s:
            self._window_start = now
            self._count = 0
        if self._count >= self.max_requests:
            return False
        self._count += 1
        return True


class AcpSessionStore:
    """
    Production-grade in-memory session store.
    Implements moltbot's createInMemorySessionStore:
    - TTL-based idle reaping
    - LRU eviction when max capacity is reached
    - Run-id tracking for cancel scoping
    """

    def __init__(
        self,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        idle_ttl_s: float = DEFAULT_IDLE_TTL_S,
    ):
        self.max_sessions = max(1, max_sessions)
        self.idle_ttl_s = max(60.0, idle_ttl_s)
        self._sessions: Dict[str, AcpSession] = {}
        self._run_id_to_session_id: Dict[str, str] = {}
        self._rate_limiter = SessionCreateRateLimiter()

    def _reap_idle(self):
        cutoff = time.time() - self.idle_ttl_s
        to_remove = [
            sid for sid, s in self._sessions.items()
            if s.active_run_id is None and s.last_touched_at < cutoff
        ]
        for sid in to_remove:
            self._remove_session(sid)

    def _evict_oldest_idle(self) -> bool:
        oldest_sid: Optional[str] = None
        oldest_ts = float("inf")
        for sid, session in self._sessions.items():
            if session.active_run_id is not None:
                continue
            if session.last_touched_at < oldest_ts:
                oldest_ts = session.last_touched_at
                oldest_sid = sid
        if oldest_sid:
            self._remove_session(oldest_sid)
            return True
        return False

    def _remove_session(self, session_id: str):
        session = self._sessions.pop(session_id, None)
        if session and session.active_run_id:
            self._run_id_to_session_id.pop(session.active_run_id, None)

    def create_session(
        self,
        cascade_id: str,
        cwd: str = ".",
        session_id: Optional[str] = None,
    ) -> AcpSession:
        if not self._rate_limiter.consume():
            raise RuntimeError("ACP session creation rate limit exceeded. Retry later.")

        sid = session_id or str(uuid.uuid4())

        existing = self._sessions.get(sid)
        if existing:
            existing.cascade_id = cascade_id
            existing.cwd = cwd
            existing.touch()
            return existing

        self._reap_idle()
        if len(self._sessions) >= self.max_sessions:
            if not self._evict_oldest_idle():
                raise RuntimeError(
                    f"ACP session limit reached (max {self.max_sessions}). "
                    "Close idle ACP clients and retry."
                )

        session = AcpSession(session_id=sid, cascade_id=cascade_id, cwd=cwd)
        self._sessions[sid] = session
        return session

    def has_session(self, session_id: str) -> bool:
        return session_id in self._sessions

    def get_session(self, session_id: str) -> Optional[AcpSession]:
        session = self._sessions.get(session_id)
        if session:
            session.touch()
        return session

    def set_active_run(self, session_id: str, run_id: str):
        session = self._sessions.get(session_id)
        if not session:
            return
        session.active_run_id = run_id
        self._run_id_to_session_id[run_id] = session_id
        session.touch()

    def clear_active_run(self, session_id: str):
        session = self._sessions.get(session_id)
        if not session:
            return
        if session.active_run_id:
            self._run_id_to_session_id.pop(session.active_run_id, None)
        session.active_run_id = None
        session.touch()

    def cancel_active_run(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if not session or not session.active_run_id:
            return False
        if session.active_run_id:
            self._run_id_to_session_id.pop(session.active_run_id, None)
        session.active_run_id = None
        session.touch()
        return True

    @property
    def active_count(self) -> int:
        return sum(1 for s in self._sessions.values() if s.active_run_id)

    @property
    def total_count(self) -> int:
        return len(self._sessions)
