"""
ACP Agent — the core protocol translator between IDE (ACP over stdio) and Cortex server.
Ported from moltbot's AcpGatewayAgent (translator.ts):
- Full JSON-RPC request/response lifecycle with Promise-based prompt resolution
- Delta text chunking (only sends incremental text, like moltbot's handleDeltaEvent)
- Tool call streaming with start/update/result phases
- Session snapshot updates, rate limiting, idle TTL eviction
- Proper stop reason mapping (complete -> end_turn, cancel -> cancelled, error -> end_turn)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from typing import Any, Dict, Optional

from .client import CortexClient
from .event_mapper import (
    extract_tool_content,
    extract_tool_locations,
    format_tool_title,
    infer_tool_kind,
    parse_cortex_sse_delta,
)
from .session import AcpSession, AcpSessionStore
from .transport import StdioTransport

logger = logging.getLogger("cortex.acp.agent")

ACP_PROTOCOL_VERSION = "0.15.0"


class PendingPrompt:
    """Tracks a single in-flight prompt request (mirrors moltbot's PendingPrompt type)."""

    __slots__ = (
        "request_id", "session_id", "cascade_id", "run_id",
        "future", "stream_task",
        "tool_calls", "accumulated_text",
    )

    def __init__(self, request_id: Any, session_id: str, cascade_id: str, run_id: str):
        self.request_id = request_id
        self.session_id = session_id
        self.cascade_id = cascade_id
        self.run_id = run_id
        self.future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.stream_task: Optional[asyncio.Task] = None
        # Active tool calls keyed by tool_call_id
        self.tool_calls: Dict[str, Dict[str, Any]] = {}
        # Accumulated full text for replace_content handling
        self.accumulated_text: str = ""


class AcpAgent:
    """
    Production ACP-to-Cortex bridge agent.
    Full feature parity with moltbot's AcpGatewayAgent.
    """

    def __init__(
        self,
        transport: StdioTransport,
        client: CortexClient,
        default_cascade_id: Optional[str] = None,
        prefix_cwd: bool = True,
        verbose: bool = False,
    ):
        self.transport = transport
        self.client = client
        self.default_cascade_id = default_cascade_id
        self.prefix_cwd = prefix_cwd

        self.session_store = AcpSessionStore()
        self.pending_prompts: Dict[str, PendingPrompt] = {}

        self._log = (
            (lambda msg: logger.info(msg))
            if verbose
            else (lambda msg: None)
        )

    async def start(self):
        """Main event loop: read JSON-RPC messages from stdio and dispatch."""
        self._log("AcpAgent ready, listening on stdio")
        def _task_done_cb(task: asyncio.Task):
            if task.cancelled():
                return
            exc = task.exception()
            if exc:
                logger.error(f"Unhandled dispatch error: {exc}", exc_info=exc)

        try:
            async for msg in self.transport.read_messages():
                # Each request handled independently to avoid head-of-line blocking
                task = asyncio.create_task(self._dispatch(msg))
                task.add_done_callback(_task_done_cb)
        except Exception as e:
            logger.error(f"Agent main loop crashed: {e}", exc_info=True)



    # ── JSON-RPC dispatch ──

    async def _dispatch(self, msg: Dict[str, Any]):
        method = msg.get("method")
        params = msg.get("params", {})
        req_id = msg.get("id")

        if not method:
            return

        try:
            handler = {
                "initialize": self._handle_initialize,
                "newSession": self._handle_new_session,
                "loadSession": self._handle_load_session,
                "listSessions": self._handle_list_sessions,
                "unstable_listSessions": self._handle_list_sessions,
                "prompt": self._handle_prompt,
                "cancel": self._handle_cancel,
                "authenticate": self._handle_authenticate,
                "setSessionMode": self._handle_set_mode,
                "setSessionConfigOption": self._handle_set_config,
            }.get(method)

            if handler:
                result = await handler(req_id, params)
            else:
                self._log(f"Unsupported method: {method}")
                result = {}

            # Self-responding methods send their own JSON-RPC response;
            # they return None to signal "I already replied".
            if result is not None and req_id is not None:
                await self._send_result(req_id, result)

        except Exception as e:
            logger.error(f"Error handling {method}: {e}", exc_info=True)
            if req_id is not None:
                await self._send_error(req_id, -32603, str(e))

    # ── Protocol handlers ──

    async def _handle_initialize(self, req_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "protocolVersion": ACP_PROTOCOL_VERSION,
            "agentCapabilities": {
                "loadSession": True,
                "promptCapabilities": {
                    "image": True,
                    "audio": False,
                    "embeddedContext": True,
                },
                "mcpCapabilities": {"http": False, "sse": False},
                "sessionCapabilities": {"list": {}},
            },
            "agentInfo": {
                "name": "cortex-acp",
                "title": "Cortex ACP Bridge",
                "version": "1.0.0",
            },
            "authMethods": [],
        }

    async def _handle_new_session(self, req_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        session_id = str(uuid.uuid4())
        meta = params.get("_meta", {})
        cascade_id = (
            meta.get("sessionKey")
            or self.default_cascade_id
            or uuid.uuid4().hex[:16]
        )
        cwd = params.get("cwd", os.getcwd())

        session = self.session_store.create_session(
            cascade_id=cascade_id,
            cwd=cwd,
            session_id=session_id,
        )
        self._log(f"newSession: {session.session_id} -> {session.cascade_id}")

        result = {
            "sessionId": session_id,
            "configOptions": [],
            "modes": {
                "currentModeId": "adaptive",
                "availableModes": [
                    {"id": "adaptive", "name": "Adaptive"},
                ],
            },
        }
        # Send response first, then session_info notification
        # (IDE expects newSession response before accepting session notifications)
        await self._send_result(req_id, result)
        await self._send_session_info(session_id, cascade_id)
        return None  # Already sent response manually

    async def _handle_load_session(self, req_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        session_id = params.get("sessionId")
        if not session_id:
            raise ValueError("sessionId required for loadSession")

        meta = params.get("_meta", {})
        cascade_id = (
            meta.get("sessionKey")
            or self.default_cascade_id
            or session_id
        )
        cwd = params.get("cwd", os.getcwd())

        session = self.session_store.create_session(
            cascade_id=cascade_id,
            cwd=cwd,
            session_id=session_id,
        )
        self._log(f"loadSession: {session.session_id} -> {session.cascade_id}")

        result = {
            "configOptions": [],
            "modes": {
                "currentModeId": "adaptive",
                "availableModes": [{"id": "adaptive", "name": "Adaptive"}],
            },
        }
        # Send response first, then session_info notification
        await self._send_result(req_id, result)
        await self._send_session_info(session_id, cascade_id)
        return None  # Already sent response manually

    async def _handle_list_sessions(self, req_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        raw_sessions = await self.client.list_sessions()
        cwd = params.get("cwd", os.getcwd())
        sessions = []
        for s in raw_sessions:
            cascade_id = s.get("cascade_id", "")
            sessions.append({
                "sessionId": cascade_id,
                "cwd": cwd,
                "title": s.get("display_name") or s.get("model", cascade_id),
                "updatedAt": s.get("updated_at"),
                "_meta": {"sessionKey": cascade_id},
            })
        return {"sessions": sessions, "nextCursor": None}

    async def _handle_prompt(self, req_id: Any, params: Dict[str, Any]):
        """
        Handles prompt requests. This method DOES NOT return a result directly.
        Instead, it creates a Future that resolves when the SSE stream completes.
        The response is sent back to the IDE when the future resolves.
        """
        session_id = params.get("sessionId", "")
        session = self.session_store.get_session(session_id)
        if not session:
            await self._send_error(req_id, -32603, f"Session {session_id} not found")
            return

        # Cancel any stale pending prompt for this session.
        # Await the stale task to fully finish before proceeding, preventing
        # its finally-block tool_call_updates from interleaving with the new prompt.
        stale = self.pending_prompts.pop(session_id, None)
        if stale:
            self.session_store.cancel_active_run(session_id)
            if stale.stream_task and not stale.stream_task.done():
                stale.stream_task.cancel()
                try:
                    await stale.stream_task
                except (asyncio.CancelledError, Exception):
                    pass
            if not stale.future.done():
                stale.future.set_result({"stopReason": "cancelled"})

        # Extract text from ACP prompt content blocks
        prompt_content = params.get("prompt", {})
        blocks = prompt_content.get("content", [])
        text = self._extract_prompt_text(blocks)

        # Prefix working directory (like moltbot's prefixCwd)
        if self.prefix_cwd and text.strip():
            display_cwd = session.cwd.replace(os.path.expanduser("~"), "~")
            text = f"[Working directory: {display_cwd}]\n\n{text}"

        if not text.strip():
            await self._send_result(req_id, {"stopReason": "end_turn"})
            return

        # Create tracking state
        run_id = str(uuid.uuid4())
        pending = PendingPrompt(req_id, session_id, session.cascade_id, run_id)
        self.pending_prompts[session_id] = pending
        self.session_store.set_active_run(session_id, run_id)

        # Launch stream task
        pending.stream_task = asyncio.create_task(self._run_stream(pending, text))

        # Block until stream completes
        try:
            result = await pending.future
            await self._send_result(req_id, result)
        except asyncio.CancelledError:
            await self._send_result(req_id, {"stopReason": "cancelled"})
        finally:
            self.pending_prompts.pop(session_id, None)
            self.session_store.clear_active_run(session_id)

    async def _handle_cancel(self, req_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        session_id = params.get("sessionId", "")
        self._log(f"cancel: {session_id}")

        pending = self.pending_prompts.get(session_id)
        session = self.session_store.get_session(session_id)

        # Cancel the local stream task FIRST (fast, no IO) so the future resolves
        # before we await the potentially slow HTTP abort call.
        if pending:
            if pending.stream_task and not pending.stream_task.done():
                pending.stream_task.cancel()
            if not pending.future.done():
                pending.future.set_result({"stopReason": "cancelled"})

        # Then tell the server to stop (may be slow, but future is already resolved)
        if session:
            self.session_store.cancel_active_run(session_id)
            # Fire-and-forget abort to not block the cancel response
            abort_task = asyncio.create_task(self.client.abort(session.cascade_id))
            abort_task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)

        return {}

    async def _handle_authenticate(self, req_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        return {}

    async def _handle_set_mode(self, req_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        return {}

    async def _handle_set_config(self, req_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        return {}

    # ── Stream processing (the heart of the bridge) ──

    async def _run_stream(self, pending: PendingPrompt, text: str):
        """
        Consume Cortex SSE stream and translate events to ACP session updates.
        This mirrors moltbot's handleChatEvent + handleAgentEvent + handleDeltaEvent.
        """
        stop_reason = "end_turn"

        try:
            async for ev in self.client.chat_stream(pending.cascade_id, text):
                event_type = ev.get("event")
                raw_data = ev.get("data")

                if event_type == "done":
                    break
                elif event_type == "error":
                    stop_reason = "end_turn"  # moltbot maps errors to end_turn, not a hard crash
                    await self._emit_message(pending.session_id, f"\n\n❌ Error: {raw_data}", "failed")
                    break
                elif event_type == "stream" and isinstance(raw_data, dict):
                    await self._process_sse_event(pending, raw_data)

        except asyncio.CancelledError:
            stop_reason = "cancelled"
        except Exception as e:
            logger.error(f"Stream error for {pending.cascade_id}: {e}", exc_info=True)
            stop_reason = "end_turn"
        finally:
            # Finalize any still-in-progress tool calls
            for tc_id, tc_state in list(pending.tool_calls.items()):
                if tc_state.get("status") == "in_progress":
                    await self._emit_tool_update(
                        pending.session_id, tc_id, "failed",
                        raw_output="Stream ended before tool completed",
                    )
            pending.tool_calls.clear()

            if not pending.future.done():
                pending.future.set_result({"stopReason": stop_reason})

    async def _process_sse_event(self, pending: PendingPrompt, data: Dict[str, Any]):
        """Parse a single Cortex SSE dict and emit the corresponding ACP update."""
        event_type, event_data = parse_cortex_sse_delta(data)

        if event_type == "content":
            # Delta text chunking (moltbot's handleDeltaEvent pattern)
            text = str(event_data or "")
            if text:
                pending.accumulated_text += text
                await self._emit_message_chunk(pending.session_id, text)

        elif event_type == "replace_content":
            # Cortex's replace_content replaces the accumulated text
            replacement = str(event_data or "")
            if replacement:
                pending.accumulated_text = replacement
                await self._emit_message_chunk(pending.session_id, replacement)

        elif event_type == "thought":
            # Map to ACP thought/reasoning streaming
            thought_text = str(event_data or "")
            if thought_text:
                await self.transport.send_message({
                    "jsonrpc": "2.0",
                    "method": "sessionUpdate",
                    "params": {
                        "sessionId": pending.session_id,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": f"💭 {thought_text}"},
                        },
                    },
                })

        elif event_type == "tool_call":
            await self._handle_tool_call_event(pending, event_data)

        elif event_type == "cascade_id":
            # First event; update cascade_id mapping if different
            new_cascade = str(event_data or "")
            if new_cascade and new_cascade != pending.cascade_id:
                pending.cascade_id = new_cascade
                session = self.session_store.get_session(pending.session_id)
                if session:
                    session.cascade_id = new_cascade

    async def _handle_tool_call_event(self, pending: PendingPrompt, tool_data: Any):
        """
        Map Cortex's tool_call event dict to ACP tool_call / tool_call_update.
        
        Cortex tool_data format:
          {"toolType": "...", "title": "...", "status": 1|3|5, "stepIndex": N,
           "arguments": "...", "content": "...", "durationMs": ...,
           "commandId": "...", "awaitingAnswer": bool, "question": "...", "options": [...]}
        
        Status codes: 1=start, 3=completed, 5=error
        """
        if not isinstance(tool_data, dict):
            return

        tool_name = tool_data.get("toolType", "unknown")
        tool_title = tool_data.get("title") or tool_name
        status_code = tool_data.get("status", 1)
        step_idx = tool_data.get("stepIndex", 0)

        # Stable tool ID based on cascade + step index
        tool_call_id = f"tc_{pending.cascade_id}_{step_idx}"

        if status_code == 1:  # START
            # Parse arguments
            raw_args = tool_data.get("arguments", "")
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args) if raw_args else {}
                except (json.JSONDecodeError, ValueError):
                    args = {"raw": raw_args} if raw_args else {}
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                args = {}

            kind = infer_tool_kind(tool_name)
            locations = extract_tool_locations(args)

            pending.tool_calls[tool_call_id] = {
                "status": "in_progress",
                "title": format_tool_title(tool_name, args),
                "kind": kind,
                "args": args,
            }

            update: Dict[str, Any] = {
                "sessionUpdate": "tool_call",
                "toolCallId": tool_call_id,
                "status": "in_progress",
                "title": format_tool_title(tool_name, args),
                "rawInput": args,
                "kind": kind,
            }
            if locations:
                update["locations"] = locations

            await self.transport.send_message({
                "jsonrpc": "2.0",
                "method": "sessionUpdate",
                "params": {"sessionId": pending.session_id, "update": update},
            })

        else:  # UPDATE or RESULT (status 3=completed, 5=error)
            if tool_call_id not in pending.tool_calls:
                # Arrived without a start event. Recover gracefully.
                pending.tool_calls[tool_call_id] = {
                    "status": "in_progress",
                    "title": tool_title,
                    "kind": infer_tool_kind(tool_name),
                }

            acp_status = "completed" if status_code == 3 else "failed"
            raw_output = tool_data.get("content", "")
            content = extract_tool_content(raw_output) or raw_output
            locations = extract_tool_locations(raw_output)

            update: Dict[str, Any] = {
                "sessionUpdate": "tool_call_update",
                "toolCallId": tool_call_id,
                "status": acp_status,
                "rawOutput": raw_output,
                "content": content,
            }
            if locations:
                update["locations"] = locations

            await self.transport.send_message({
                "jsonrpc": "2.0",
                "method": "sessionUpdate",
                "params": {"sessionId": pending.session_id, "update": update},
            })

            pending.tool_calls.pop(tool_call_id, None)

    # ── ACP notification helpers ──

    async def _emit_message_chunk(self, session_id: str, text: str):
        """Emit an agent_message_chunk (moltbot's handleDeltaEvent)."""
        await self.transport.send_message({
            "jsonrpc": "2.0",
            "method": "sessionUpdate",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": text},
                },
            },
        })

    async def _emit_message(self, session_id: str, text: str, status: str):
        """Emit a full message update."""
        await self.transport.send_message({
            "jsonrpc": "2.0",
            "method": "sessionUpdate",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "message",
                    "content": text,
                    "status": status,
                },
            },
        })

    async def _emit_tool_update(
        self, session_id: str, tool_id: str, status: str, raw_output: str = ""
    ):
        await self.transport.send_message({
            "jsonrpc": "2.0",
            "method": "sessionUpdate",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": tool_id,
                    "status": status,
                    "rawOutput": raw_output,
                    "content": raw_output,
                },
            },
        })

    async def _send_session_info(self, session_id: str, cascade_id: str):
        """Send session_info_update notification (mirrors moltbot's sendSessionSnapshotUpdate)."""
        await self.transport.send_message({
            "jsonrpc": "2.0",
            "method": "sessionUpdate",
            "params": {
                "sessionId": session_id,
                "update": {
                    "sessionUpdate": "session_info_update",
                    "title": cascade_id,
                },
            },
        })

    # ── Utilities ──

    def _extract_prompt_text(self, blocks: list) -> str:
        """Extract text from ACP content blocks (mirrors moltbot's extractTextFromPrompt)."""
        parts = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text = block.get("text", "")
                if text:
                    parts.append(text)
            elif btype == "resource":
                resource = block.get("resource", {})
                text = resource.get("text", "") if isinstance(resource, dict) else ""
                if text:
                    parts.append(text)
            elif btype == "resource_link":
                uri = block.get("uri", "")
                title = block.get("title", "")
                label = f"[Resource link ({title})] {uri}" if title else f"[Resource link] {uri}"
                parts.append(label)
        return "\n".join(parts)

    async def _send_result(self, req_id: Any, result: Any):
        if req_id is not None:
            await self.transport.send_message({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": result,
            })

    async def _send_error(self, req_id: Any, code: int, message: str):
        if req_id is not None:
            await self.transport.send_message({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": code, "message": message},
            })
