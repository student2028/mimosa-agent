"""
IDE Tools
Allows the Cortex agent to open and control the user's IDE.
"""
from __future__ import annotations

import asyncio
from typing import Any

from cortex.bridge.server import get_bridge_server
from cortex.tools.base import ExecutionContext, StepResult, Tool


class JumpToLineTool(Tool):
    def tool_name(self) -> str:
        return "ide_jump_to_line"

    def tool_description(self) -> str:
        return "Open a specific file in the user's IDE and scroll to a specific line."

    def tool_parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "line": {"type": "integer"},
            },
            "required": ["file_path", "line"],
        }

    async def _run_jump(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        file_path = arguments.get("file_path", "")
        line = int(arguments.get("line", 1))
        srv = get_bridge_server()
        if not srv or not srv.active_connections:
            return StepResult.error_result(
                "No IDE currently connected to Bridge server."
            )
        try:
            await srv.request_open_editor(file_path, line)
            return StepResult(
                output=f"Requested IDE to jump to {file_path}:{line}",
                success=True,
                metadata={},
            )
        except Exception as e:
            return StepResult.error_result(str(e))

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._run_jump(arguments, context))
        return StepResult.error_result(
            "ide_jump_to_line must run on the async executor path."
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        return await self._run_jump(arguments, context)
