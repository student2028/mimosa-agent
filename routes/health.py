"""Health check endpoint."""

from __future__ import annotations

import logging
import time

from fastapi import APIRouter

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


@router.get("/health")
async def health():
    import resource

    from server import (
        _MIMOSA_VERSION,
        _mcp_manager,
        _server_start_time,
        get_session_manager,
    )

    mem_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)
    session_count = len(get_session_manager()._sessions) if get_session_manager() else 0
    return {
        "status": "ok",
        "version": _MIMOSA_VERSION,
        "mode": "cascade",
        "uptime_seconds": round(time.time() - _server_start_time, 1),
        "active_sessions": session_count,
        "mcp_connections": len(_mcp_manager.get_server_states()) if _mcp_manager else 0,
        "memory_mb": round(mem_mb, 1),
    }
