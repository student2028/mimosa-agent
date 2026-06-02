"""Tests for cortex/tools/mcp_client.py — stdio MCP bridge."""

import asyncio
import json
import sys
from pathlib import Path

from cortex.integrations.mcp_client import (
    StdioMCPServerSpec,
    default_mcp_config_path,
    load_mcp_servers_dict,
    resolve_mcp_config_path,
    stdio_mcp_session,
)


def test_resolve_prefers_mcp_json(tmp_path):
    (tmp_path / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {}}), encoding="utf-8"
    )
    (tmp_path / "mcp.json").write_text(
        json.dumps({"mcpServers": {"a": {"command": "x"}}}), encoding="utf-8"
    )
    p = resolve_mcp_config_path(tmp_path)
    assert p is not None and p.name == "mcp.json"


def test_resolve_fallback_mcp_config_json(tmp_path):
    (tmp_path / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {}}), encoding="utf-8"
    )
    p = resolve_mcp_config_path(tmp_path)
    assert p is not None and p.name == "mcp_config.json"


def test_resolve_none_when_missing(tmp_path):
    assert resolve_mcp_config_path(tmp_path) is None


def test_default_mcp_config_path(tmp_path):
    assert default_mcp_config_path(tmp_path).name == "mcp.json"


def test_load_mcp_servers_dict(tmp_path):
    (tmp_path / "mcp.json").write_text(
        json.dumps({"mcpServers": {"srv": {"command": "true"}}}),
        encoding="utf-8",
    )
    d = load_mcp_servers_dict(tmp_path)
    assert d["srv"]["command"] == "true"


def test_stdio_mcp_session_roundtrip():
    """Real subprocess FastMCP server — exercises JSON-RPC stdio path."""

    fixture = Path(__file__).resolve().parent / "fixtures" / "mock_stdio_mcp_server.py"
    assert fixture.is_file(), f"missing fixture: {fixture}"

    async def _run() -> None:
        spec = StdioMCPServerSpec(command=sys.executable, args=[str(fixture)])
        async with stdio_mcp_session(spec) as session:
            listed = await session.list_tools()
            names = [t.name for t in listed.tools]
            assert "echo_tool" in names
            result = await session.call_tool("echo_tool", {"message": "hi"})
            parts = []
            for block in result.content:
                if hasattr(block, "text"):
                    parts.append(block.text)
                elif hasattr(block, "data"):
                    parts.append(str(block.data))
                else:
                    parts.append(str(block))
            text = "\n".join(parts)
            assert "echo:hi" in text

    asyncio.run(_run())
