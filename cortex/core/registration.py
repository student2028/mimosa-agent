"""Tool registration helpers for CascadeExecutor hosts."""

from __future__ import annotations

from pathlib import Path

from cortex.tools.registry import ToolRegistry


def register_default_tools(registry: ToolRegistry) -> None:
    from cortex.tools.defaults import register_default_tools as _register_default_tools

    _register_default_tools(registry)


def register_configured_tools(registry: ToolRegistry, config: object) -> None:
    from cortex.tools.defaults import register_configured_tools as _register_configured_tools

    _register_configured_tools(registry, config)


def register_mcp_tools(
    registry: ToolRegistry,
    mcp_manager: "MCPManager | None",
) -> int:
    """
    Register tools discovered from external MCP servers.

    Call after ``await mcp_manager.connect_all_async()`` so ``tools/list`` has run.
    """
    if mcp_manager is None:
        return 0
    return mcp_manager.register_tools_to_registry(registry)


async def register_mcp_tools_from_config(
    registry: ToolRegistry,
    config_dir: str | Path,
) -> "MCPManager":
    """
    Load ``.cortex/mcp.json`` (or legacy ``mcp_config.json``), connect stdio/HTTP
    servers, and register proxy tools on ``registry``.
    """
    from cortex.extensions.mcp_manager import MCPManager

    mgr = MCPManager(config_dir=str(config_dir))
    mgr.load_config()
    await mgr.connect_all_async()
    register_mcp_tools(registry, mgr)
    return mgr


# TYPE_CHECKING import for annotations only
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cortex.extensions.mcp_manager import MCPManager
