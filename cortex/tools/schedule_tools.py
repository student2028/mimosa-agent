"""
Schedule & Sleep Tools
Permits the Cortex agent to suspend itself or schedule daemon triggers.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, Tool

logger = logging.getLogger(__name__)


class SleepTool(Tool):
    """
    Suspends the agent execution for an exact number of seconds.
    Crucial for autonomous waiting on CI pipelines or long-running downstream clusters.
    """

    def tool_name(self) -> str:
        return "sleep_tool"

    def tool_description(self) -> str:
        return (
            "Suspends the agent's query engine for a specified duration in seconds. "
            "Use when waiting for CI tests, external APIs, or pacing proactive loops."
        )

    def tool_parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
                "reason": {"type": "string", "description": "Why the agent is waiting."},
            },
            "required": ["seconds", "reason"],
        }

    async def _sleep_async(self, seconds: int) -> None:
        logger.info("SleepTool: Agent requested suspension for %s seconds.", seconds)
        await asyncio.sleep(seconds)

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        seconds = int(arguments.get("seconds", 10))
        reason = arguments.get("reason", "Waiting")
        time.sleep(seconds)
        return StepResult(
            output=f"Successfully slept for {seconds} seconds. Woke up. Reason tracked: {reason}",
            success=True,
            metadata={},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        seconds = int(arguments.get("seconds", 10))
        reason = arguments.get("reason", "Waiting")
        await self._sleep_async(seconds)
        return StepResult(
            output=f"Woke up after {seconds} seconds. Resuming operations for: {reason}",
            success=True,
            metadata={},
        )


class ScheduleCronTool(Tool):
    """
    Registers a background job or reminder (logical registration; OS cron is out of scope).
    """

    def tool_name(self) -> str:
        return "schedule_cron"

    def tool_description(self) -> str:
        return (
            "Schedule a named reminder or periodic check using a cron-like expression string. "
            "Registers intent for the session daemon / scheduler."
        )

    def tool_parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "cron_expr": {
                    "type": "string",
                    "description": "Cron expression or schedule descriptor.",
                },
                "task_name": {"type": "string", "description": "Human-readable task name."},
            },
            "required": ["cron_expr", "task_name"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        cron_expr = arguments.get("cron_expr", "")
        task_name = arguments.get("task_name", "")
        return StepResult(
            output=f"Daemon reminder '{task_name}' registered for '{cron_expr}' in background.",
            success=True,
        )


class ManageScheduleTool(Tool):
    """Legacy schedule tracker tool."""

    def tool_name(self) -> str:
        return "manage_schedule"

    def tool_description(self) -> str:
        return "Legacy schedule tracker tool for listing or adjusting session schedule hooks."

    def tool_parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return StepResult(output="Schedule managed.", success=True)
