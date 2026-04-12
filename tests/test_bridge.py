"""
Tests for Cortex Bridge WebSocket server — no asyncio deadlock, state + prompt hook.
"""
from __future__ import annotations

import asyncio
import json
import socket
from unittest.mock import patch

import pytest

from cortex.bridge.server import BridgeServer


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    _, port = s.getsockname()
    s.close()
    return port


def test_bridge_cursor_and_open_editor_no_deadlock():
    """Connect, send CursorMoved, await server-side OpenEditor; must complete."""

    async def _run():
        import websockets

        port = _free_port()
        srv = BridgeServer(host="127.0.0.1", port=port)
        ws_server = await srv.start()
        assert ws_server is not None

        received: list[dict] = []

        async def client():
            uri = f"ws://127.0.0.1:{port}"
            async with websockets.connect(uri) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "method": "CursorMoved",
                            "params": {
                                "file_path": "/x/a.py",
                                "cursor_position": {"line": 3, "character": 0},
                                "content_snippet": "x = 1\n",
                                "diagnostics": [
                                    {
                                        "severity": "error",
                                        "message": "bad",
                                        "range": {
                                            "start": {"line": 2, "character": 0},
                                        },
                                    }
                                ],
                            },
                        }
                    )
                )
                await asyncio.sleep(0.05)
                await srv.request_open_editor("/x/a.py", 99)
                raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                received.append(json.loads(raw))

        await asyncio.wait_for(client(), timeout=5.0)

        state = srv.get_latest_editor_state()
        assert state is not None
        assert state.get("file_path") == "/x/a.py"
        assert state["cursor_position"]["line"] == 3

        assert len(received) == 1
        assert received[0].get("method") == "OpenEditor"
        assert received[0]["params"]["line"] == 99

        ws_server.close()
        await ws_server.wait_closed()

    asyncio.run(_run())


def test_build_bridge_context_appended_to_system(monkeypatch):
    """build_bridge_context is merged into the first system message after marathon hook."""
    import cortex.bridge.server as bridge_mod
    from cortex.config import CascadeConfig
    from cortex.engine import CascadeExecutor
    from cortex.tools.registry import ToolRegistry

    port = _free_port()
    fake_srv = BridgeServer(host="127.0.0.1", port=port)
    fake_srv._latest_editor_state = {
        "file_path": "/proj/foo.py",
        "cursor_position": {"line": 7, "character": 2},
        "content_snippet": "print(1)",
        "diagnostics": [
            {
                "severity": "error",
                "message": "syntax",
                "range": {"start": {"line": 6, "character": 0}},
            }
        ],
    }
    monkeypatch.setattr(bridge_mod, "_bridge_server", fake_srv)

    cfg = CascadeConfig()
    cfg.memory_enabled = False
    cfg.prompt.token_target = 0
    ex = CascadeExecutor(config=cfg, tool_registry=ToolRegistry())
    msgs = ex._build_prompt("hi", None)
    sys0 = next(m for m in msgs if m.role.value == "system")
    text = sys0.content if isinstance(sys0.content, str) else ""
    assert "Live IDE Context" in text
    assert "/proj/foo.py" in text
    assert "syntax" in text
