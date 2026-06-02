"""Terminal output reading — resolves PTY, background, and legacy command state."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.utils.process_manager import get_background_process


@dataclass(frozen=True)
class TerminalSnapshot:
    pid: str
    status: str
    elapsed: float
    output: str
    command: str | None = None


def resolve_terminal(
    pid: str,
    context: ExecutionContext,
    *,
    max_chars: int = 5000,
) -> TerminalSnapshot | None:
    """Resolve terminal output from PTY, background commands, or context metadata."""
    terminal = getattr(context, "shared_terminal", None)
    if terminal and terminal.id == pid:
        exit_code, output, elapsed = terminal.check_status(max_chars=max_chars)
        status = "done" if exit_code is not None else "running"
        return TerminalSnapshot(
            pid=pid,
            status=status,
            elapsed=elapsed,
            output=output,
            command=getattr(terminal, "bg_command", None),
        )

    bg_cmd = get_background_process(context, pid)
    if bg_cmd:
        status = "done" if bg_cmd.is_done else "running"
        return TerminalSnapshot(
            pid=pid,
            status=status,
            elapsed=bg_cmd.elapsed,
            output=bg_cmd.get_output(max_chars=max_chars),
            command=bg_cmd.command,
        )

    cmd_info = context.running_commands.get(pid)
    if cmd_info:
        elapsed = time.time() - cmd_info.get("start_time", 0)
        return TerminalSnapshot(
            pid=pid,
            status=cmd_info.get("status", "unknown"),
            elapsed=elapsed,
            output="",
            command=cmd_info.get("command"),
        )

    return None


def format_terminal_snapshot(snapshot: TerminalSnapshot) -> str:
    if snapshot.output:
        return (
            f"Terminal {snapshot.pid}: status={snapshot.status}, "
            f"elapsed={snapshot.elapsed:.1f}s\nOutput:\n{snapshot.output}"
        )
    command_suffix = f", command={snapshot.command}" if snapshot.command else ""
    return (
        f"Terminal {snapshot.pid}: status={snapshot.status}, "
        f"elapsed={snapshot.elapsed:.1f}s{command_suffix}"
    )


class ReadTerminalTool(Tool):
    """Read output from a terminal or background command."""

    def tool_name(self) -> str:
        return "read_terminal"

    def tool_description(self) -> str:
        return (
            "Read the current output of a background terminal/command. "
            "Returns actual stdout/stderr content, status, and elapsed time."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "ProcessID": {
                    "type": "string",
                    "description": "Process ID or command ID of the terminal to read.",
                },
                "MaxChars": {
                    "type": "integer",
                    "description": "Max output characters (default 5000).",
                    "default": 5000,
                },
            },
            "required": ["ProcessID"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        pid = arguments.get("ProcessID", "")
        max_chars = arguments.get("MaxChars", 5000)

        if not pid:
            return StepResult.error_result("ProcessID is required", StepType.READ_TERMINAL)

        snapshot = resolve_terminal(pid, context, max_chars=max_chars)
        if snapshot is None:
            return StepResult.error_result(
                f"Terminal/process {pid} not found", StepType.READ_TERMINAL
            )

        return StepResult(
            output=format_terminal_snapshot(snapshot),
            step_type=StepType.READ_TERMINAL,
            metadata={"command_id": pid, "status": snapshot.status},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        pid = arguments.get("ProcessID", "")
        max_chars = arguments.get("MaxChars", 5000)

        if not pid:
            return StepResult.error_result("ProcessID is required", StepType.READ_TERMINAL)

        terminal = getattr(context, "shared_terminal", None)
        if terminal and terminal.id == pid:
            exit_code, output, elapsed = await terminal.check_status_async(
                max_chars=max_chars
            )
            status = "done" if exit_code is not None else "running"
            snapshot = TerminalSnapshot(
                pid=pid,
                status=status,
                elapsed=elapsed,
                output=output,
                command=getattr(terminal, "bg_command", None),
            )
            return StepResult(
                output=format_terminal_snapshot(snapshot),
                step_type=StepType.READ_TERMINAL,
                metadata={"command_id": pid, "status": status},
            )

        return await asyncio.to_thread(self.execute, arguments, context)


TOOLS = [ReadTerminalTool()]
