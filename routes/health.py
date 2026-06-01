"""Health check endpoint."""

from __future__ import annotations

import logging
import resource
import time

from fastapi import APIRouter

from cortex.state.session import get_session_manager
from host.app_state import get_mimosa_state

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


@router.get("/health")
async def health():
    state = get_mimosa_state()
    mem_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)
    sm = get_session_manager()
    session_count = len(sm._sessions) if sm else 0
    return {
        "status": "ok",
        "version": state.version,
        "mode": "cascade",
        "uptime_seconds": round(time.time() - state.server_start_time, 1),
        "active_sessions": session_count,
        "mcp_connections": len(state.mcp_manager.get_server_states()) if state.mcp_manager else 0,
        "memory_mb": round(mem_mb, 1),
    }
