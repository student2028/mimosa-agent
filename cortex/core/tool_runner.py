"""Tool call validation and execution for CascadeExecutor."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from cortex.tools.base import StepResult

if TYPE_CHECKING:
    from cortex.core.engine import CascadeExecutor

logger = logging.getLogger(__name__)


def _normalize_arguments(handler: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    if not hasattr(handler, "tool_parameters"):
        return arguments
    schema_props = handler.tool_parameters().get("properties", {})
    canonical_map = {k.lower(): k for k in schema_props}
    normalized: dict[str, Any] = {}
    for key, value in arguments.items():
        normalized[canonical_map.get(key.lower(), key)] = value
    return normalized


def _check_tool_allowed(executor: CascadeExecutor, tool_name: str) -> StepResult | None:
    if tool_name in executor.config.disabled_tools:
        return StepResult.error_result(
            f"Tool '{tool_name}' is disabled for this session."
        )

    if tool_name in executor._mode_profile.blocked_tools:
        mode = executor._mode_profile.mode_name
        return StepResult.error_result(
            f"Tool '{tool_name}' is not available in {mode} mode. "
            f"Switch to Code mode to use this tool."
        )

    if executor.config.allowed_tools and tool_name not in executor.config.allowed_tools:
        from cortex.tools.registry import ToolRegistry

        if tool_name not in ToolRegistry.ALWAYS_AVAILABLE:
            logger.warning("Blocked tool '%s' — not in allowed_tools whitelist", tool_name)
            return StepResult.error_result(
                f"Tool '{tool_name}' is not allowed in this agent profile. "
                f"Available tools: {sorted(executor.config.allowed_tools)}"
            )
    return None


def execute_tool(
    executor: CascadeExecutor,
    tool_name: str,
    arguments: dict[str, Any],
) -> StepResult:
    """Execute a single tool call (sync)."""
    blocked = _check_tool_allowed(executor, tool_name)
    if blocked is not None:
        return blocked

    handler = executor.tool_registry.get_handler(tool_name)
    if not handler:
        return StepResult.error_result(f"Unknown tool: {tool_name}")

    arguments = _normalize_arguments(handler, arguments)
    error = handler.validate_arguments(arguments)
    if error:
        return StepResult.error_result(f"Invalid arguments: {error}")

    try:
        return handler.execute(arguments, executor._execution_context)
    except Exception as e:
        logger.error("Tool %s failed: %s", tool_name, e, exc_info=True)
        return StepResult.error_result(f"Tool execution failed: {e}")


async def execute_tool_async(
    executor: CascadeExecutor,
    tool_name: str,
    arguments: dict[str, Any],
) -> StepResult:
    """Execute a single tool call (async)."""
    blocked = _check_tool_allowed(executor, tool_name)
    if blocked is not None:
        return blocked

    handler = executor.tool_registry.get_handler(tool_name)
    if not handler:
        return StepResult.error_result(f"Unknown tool: {tool_name}")

    arguments = _normalize_arguments(handler, arguments)
    error = handler.validate_arguments(arguments)
    if error:
        return StepResult.error_result(f"Invalid arguments: {error}")

    try:
        return await handler.async_execute(arguments, executor._execution_context)
    except Exception as e:
        logger.error("Tool %s failed: %s", tool_name, e, exc_info=True)
        return StepResult.error_result(f"Tool execution failed: {e}")
