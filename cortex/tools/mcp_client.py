"""
MCP Client Tools — configuration loaders and stdio session builders 
for connecting Cortex to external MCP servers.
"""

import json
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

logger = logging.getLogger(__name__)

@dataclass
class StdioMCPServerSpec:
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)

def default_mcp_config_path(base_dir: str | Path) -> Path:
    return Path(base_dir) / "mcp.json"

def resolve_mcp_config_path(base_dir: str | Path) -> Path | None:
    path1 = Path(base_dir) / "mcp.json"
    if path1.is_file():
        return path1
    path2 = Path(base_dir) / "mcp_config.json"
    if path2.is_file():
        return path2
    return None

def load_mcp_servers_dict(base_dir: str | Path) -> dict[str, Any]:
    path = resolve_mcp_config_path(base_dir)
    if not path:
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get("mcpServers", {})
    except Exception as e:
        logger.error(f"Failed to load MCP config {path}: {e}")
        return {}

@asynccontextmanager
async def stdio_mcp_session(spec: StdioMCPServerSpec) -> AsyncIterator[ClientSession]:
    full_env = os.environ.copy()
    full_env.update(spec.env)
    
    params = StdioServerParameters(
        command=spec.command,
        args=spec.args,
        env=full_env
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            yield session
