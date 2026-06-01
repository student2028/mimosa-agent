"""
MCP Proxy Tool — wraps MCP server tools as native Agent tools.

Each MCPProxyTool instance represents a single tool discovered from an
external MCP server. It translates the MCP tool schema into the Agent's
ToolConverter format and proxies execute() calls through the MCPManager.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
from typing import Any, TYPE_CHECKING

from cortex.extensions.mcp_manager import MCPToolError
from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

if TYPE_CHECKING:
    from cortex.extensions.mcp_manager import MCPManager, MCPToolInfo

logger = logging.getLogger(__name__)


class MCPProxyTool(Tool):
    """
    A proxy tool that wraps an MCP server's tool.

    Converts MCP tool schema → OpenAI function schema for the LLM,
    and proxies execution through the MCPManager.
    """

    def __init__(self, tool_info: MCPToolInfo, mcp_manager: MCPManager) -> None:
        self._info = tool_info
        self._mcp_manager = mcp_manager

    def tool_name(self) -> str:
        return self._info.name

    def tool_description(self) -> str:
        desc = self._info.description
        # Append server origin hint for disambiguation
        return f"{desc}\n[MCP: {self._info.server_name}]" if desc else f"MCP tool from {self._info.server_name}"

    def tool_parameters(self) -> dict:
        """Convert MCP inputSchema to OpenAI parameters format."""
        schema = self._info.input_schema
        if not schema:
            return {"type": "object", "properties": {}}
        # MCP inputSchema is already JSON Schema, which is what OpenAI expects
        return schema

    def step_type(self) -> StepType:
        return StepType.MCP_TOOL

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        """Execute by proxying to the MCP server (sync path, e.g. ThreadPoolExecutor)."""
        tool_name = self._info.name
        server_name = self._info.server_name

        logger.info(f"MCP proxy: {server_name}/{tool_name}({list(arguments.keys())})")

        timeout = 300.0
        cfg = getattr(context, "config", None)
        if cfg is not None and getattr(cfg, "step_timeout_seconds", None) is not None:
            timeout = float(cfg.step_timeout_seconds)

        coro = self._mcp_manager.async_call_tool(server_name, tool_name, arguments)
        owner = getattr(self._mcp_manager, "_owner_loop", None)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        try:
            if owner is not None and owner.is_running():
                # Session is bound to the app loop; schedule there from worker threads.
                if running is owner and threading.current_thread() is threading.main_thread():
                    return StepResult.error_result(
                        f"MCP tool '{tool_name}' cannot run synchronously on the event-loop thread",
                        step_type=StepType.MCP_TOOL,
                    )
                fut = asyncio.run_coroutine_threadsafe(coro, owner)
                try:
                    result = fut.result(timeout=timeout)
                except concurrent.futures.TimeoutError:
                    return StepResult.error_result(
                        f"MCP tool '{tool_name}' timed out after {timeout}s",
                        step_type=StepType.MCP_TOOL,
                    )
            else:
                result = asyncio.run(coro)
        except MCPToolError as e:
            return StepResult.error_result(str(e), step_type=StepType.MCP_TOOL)
        except Exception as e:
            logger.error(f"MCP proxy failed: {server_name}/{tool_name}: {e}")
            return StepResult.error_result(
                f"MCP tool '{tool_name}' failed: {e}",
                step_type=StepType.MCP_TOOL,
            )

        return StepResult(
            output=result,
            success=True,
            step_type=StepType.MCP_TOOL,
            metadata={"mcp_server": server_name},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        """Async execution path by proxying to the MCP manager's async API."""
        tool_name = self._info.name
        server_name = self._info.server_name

        logger.info(f"MCP proxy: {server_name}/{tool_name}({list(arguments.keys())})")

        try:
            result = await self._mcp_manager.async_call_tool(
                server_name, tool_name, arguments
            )
            return StepResult(
                output=result,
                success=True,
                step_type=StepType.MCP_TOOL,
                metadata={"mcp_server": server_name},
            )
        except MCPToolError as e:
            return StepResult.error_result(str(e), step_type=StepType.MCP_TOOL)
        except Exception as e:
            logger.error(f"MCP proxy failed: {server_name}/{tool_name}: {e}")
            return StepResult.error_result(
                f"MCP tool '{tool_name}' failed: {e}",
                step_type=StepType.MCP_TOOL,
            )
