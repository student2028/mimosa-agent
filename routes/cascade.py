"""
Cascade management routes — cancel, status, resume, trajectory, list.
"""

import asyncio
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

logger = logging.getLogger(__name__)

from cortex.state.session import CascadeRunState, get_session_manager
from cortex.streaming.runner import _format_sse_event
from host.app_state import get_mimosa_state

router = APIRouter(prefix="/v1/cascade", tags=["cascade"])


def _get_deps():
    state = get_mimosa_state()
    return state.cortex_dir, _format_sse_event, get_session_manager, CascadeRunState


@router.post("/{cascade_id}/cancel")
async def cancel_cascade(cascade_id: str):
    _, _, get_session_manager, _ = _get_deps()
    sm = get_session_manager()
    session = sm.get_session(cascade_id)
    if not session:
        return {"cancelled": False, "error": "session not found"}
    ok = sm.cancel_session(cascade_id)
    if ok:
        # Push a friendly cancel event into the session buffer so the
        # SSE stream (or resume) delivers a clean message instead of
        # raw connection-closed errors.
        session.push_event("final", "⏹ Canceled by user.")
        session.push_event("done", "")
    return {"cancelled": ok}


@router.post("/{cascade_id}/cancel-step/{step_idx}")
async def cancel_step(cascade_id: str, step_idx: int):
    """Interrupt the current PTY command (SIGINT) without stopping the whole cascade turn.

    Only affects StatefulTerminal-backed ``run_command``; does **not** call
    ``executor.cancel()`` so the agent loop can continue with a tool error result.
    """
    _, _, get_session_manager, _ = _get_deps()
    sm = get_session_manager()
    session = sm.get_session(cascade_id)
    if not session or not session.executor:
        return JSONResponse({"cancelled": False, "error": "session not found"}, status_code=404)

    terminal = getattr(session.executor, "_terminal", None)
    if not terminal or not hasattr(terminal, "interrupt"):
        return JSONResponse(
            {"cancelled": False, "error": "no active terminal for this session"},
            status_code=404,
        )

    await asyncio.to_thread(terminal.interrupt)
    return {"cancelled": True, "scope": "terminal_interrupt"}


@router.post("/{cascade_id}/terminal-input")
async def cascade_terminal_input(cascade_id: str, request: Request):
    """Send user input into the PTY attached to a running cascade."""
    body = await request.json()
    text = str(body.get("input") or "")
    submit = bool(body.get("submit", True))
    if not text.strip():
        return JSONResponse({"ok": False, "error": "input required"}, status_code=400)

    _, _, get_session_manager, _ = _get_deps()
    sm = get_session_manager()
    session = sm.get_session(cascade_id)
    if not session or not session.executor:
        return JSONResponse({"ok": False, "error": "session not found"}, status_code=404)

    terminal = getattr(session.executor, "_terminal", None)
    if not terminal or not hasattr(terminal, "send_input_async"):
        return JSONResponse({"ok": False, "error": "terminal not available"}, status_code=409)

    ok, message = await terminal.send_input_async(text, submit=submit)
    status_code = 200 if ok else 409
    return JSONResponse({"ok": ok, "message": message}, status_code=status_code)


@router.get("/{cascade_id}/status")
async def cascade_status(cascade_id: str):
    CORTEX_DIR, _, get_session_manager, CascadeRunState = _get_deps()
    sm = get_session_manager()
    session = sm.get_session(cascade_id)
    if not session:
        logger.warning("Cascade status: session %s not found", cascade_id[:8])
        return JSONResponse({"error": "not found"}, status_code=404)

    is_running = session.state in (CascadeRunState.RUNNING, CascadeRunState.BUSY)
    chunk_count, buffer_done = session.buffer_status()

    if is_running:
        status = "running"
    elif chunk_count > 0 and buffer_done:
        status = "completed"
    else:
        status = "idle"

    logger.warning(
        "Cascade status: %s → %s (state=%s, chunks=%d, done=%s)",
        cascade_id[:8], status, session.state.value, chunk_count, buffer_done,
    )
    return {
        "status": status,
        "cascadeId": cascade_id,
        "turnCount": session.turn_count,
        "chunkCount": chunk_count,
        "bufferDone": buffer_done,
    }


@router.get("/{cascade_id}/resume")
async def cascade_resume(cascade_id: str):
    """SSE endpoint that replays buffered events and streams live ones."""
    _, _format_sse_event, get_session_manager, _ = _get_deps()
    sm = get_session_manager()
    session = sm.get_session(cascade_id)
    if not session:
        logger.warning("Cascade resume: session %s not found", cascade_id[:8])
        return JSONResponse({"error": "not found"}, status_code=404)

    chunk_count, buffer_done = session.buffer_status()
    logger.warning(
        "Cascade resume: %s (state=%s, chunks=%d, done=%s)",
        cascade_id[:8], session.state.value, chunk_count, buffer_done,
    )

    async def resume_generator():
        async for etype, edata in session.aiter_events(start_index=0):
            formatted = _format_sse_event(cascade_id, etype, edata)
            if formatted:
                yield formatted
            if etype == "done":
                break
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        resume_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{cascade_id}/trajectory")
async def cascade_trajectory(cascade_id: str):
    """Return structured trajectory data for a cascade, restoring from checkpoint if needed."""
    CORTEX_DIR, _, get_session_manager, _ = _get_deps()
    sm = get_session_manager(checkpoint_dir=str(CORTEX_DIR / "checkpoints"))
    session = sm.get_session(cascade_id)
    if not session:
        checkpoint_path = CORTEX_DIR / "checkpoints" / f"checkpoint_{cascade_id}.json"
        if not checkpoint_path.exists():
            return JSONResponse({"error": "not found"}, status_code=404)
        session = sm.get_or_create(cascade_id, mode="code")

    data = session.to_summary()
    data["steps"] = []
    data["stats"] = {}
    data["messages"] = []

    trajectory = None
    if session.executor and session.executor.trajectory:
        trajectory = session.executor.trajectory
    elif getattr(session, "trajectory", None) is not None:
        trajectory = session.trajectory

    if trajectory:
        data["steps"] = [step.to_dict() for step in trajectory.steps]
        data["stats"] = trajectory.stats.to_dict()
        data["messages"] = trajectory.build_ui_messages()

    return data


@router.get("/list")
async def cascade_list():
    _, _, get_session_manager, _ = _get_deps()
    sm = get_session_manager()
    return {"sessions": sm.list_sessions()}
