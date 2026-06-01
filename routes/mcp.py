"""
MCP (Model Context Protocol) routes — config, states, reconnect.
"""

import asyncio
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

from host.app_state import get_mimosa_state

router = APIRouter(prefix="/v1/mcp", tags=["mcp"])


def _get_mcp_manager():
    return get_mimosa_state().mcp_manager


@router.get("")
async def get_mcp():
    return _get_mcp_manager().load_config()


@router.post("")
async def save_mcp(request: Request):
    body = await request.json()
    mgr = _get_mcp_manager()
    mgr.save_config(body)
    try:
        await mgr.reconnect_all_async()
    except (Exception, BaseException) as e:
        if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
        logger.error(f"MCP reconnect failed: {e}")
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return {"ok": True, "servers": len(mgr.get_all_tools())}


@router.get("/states")
async def mcp_states():
    return {"states": _get_mcp_manager().get_server_states()}
