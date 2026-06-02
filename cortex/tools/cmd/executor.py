"""
Command tools — run_command, command_status, send_command_input.

Implements RunCommandStringConverter / CommandStatusToolConverter in the core engine.
"""

from __future__ import annotations

import asyncio
import os
import logging
import time
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.utils.bash_guard import audit_bash_command
from cortex.utils.process_manager import (
    launch_command_sync,
    launch_command_async,
    get_session,
    StatefulTerminalAdapter,
)

logger = logging.getLogger(__name__)


class RunCommandTool(Tool):
    """
    Run a shell command.

    Implements the core component.
    Commands run synchronously up to timeout, then switch to background
    with real output capture threads.
    """

    def tool_name(self) -> str:
        return "run_command"

    def tool_description(self) -> str:
        return (
            "Run a shell command. Always set the cwd parameter. "
            "The command runs with a timeout. For long-running commands, "
            "they will be sent to the background and a command ID returned. "
            "Use command_status to check on background commands."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "CommandLine": {
                    "type": "string",
                    "description": "The exact command line to execute.",
                },
                "Cwd": {
                    "type": "string",
                    "description": "Working directory for the command.",
                },
                "TimeoutSeconds": {
                    "type": "integer",
                    "description": "Timeout in seconds (default 3600).",
                    "default": 3600,
                },
            },
            "required": ["CommandLine", "Cwd"],
        }

    def _validate_args(self, arguments: dict[str, Any], context: ExecutionContext) -> tuple[str, str, int] | StepResult:
        command = arguments.get("CommandLine", "")
        cwd = arguments.get("Cwd", "")
        timeout = arguments.get("TimeoutSeconds", 3600)

        if not command:
            return StepResult.error_result("CommandLine is required", StepType.RUN_COMMAND)
        if not cwd:
            return StepResult.error_result(
                "Cwd is required. Always set the cwd param when using run_command.",
                StepType.RUN_COMMAND,
            )

        verdict = audit_bash_command(command, cwd, context.workspace_paths)
        if not verdict.allowed:
            return StepResult.error_result(verdict.reason, StepType.RUN_COMMAND)

        terminal = getattr(context, "shared_terminal", None)
        if not terminal and not os.path.isdir(cwd):
            return StepResult.error_result(f"Cwd not found: {cwd}", StepType.RUN_COMMAND)

        return command, cwd, timeout

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        res = self._validate_args(arguments, context)
        if isinstance(res, StepResult):
            return res
        command, cwd, timeout = res

        cmd_id, is_bg, exit_code, output = launch_command_sync(command, cwd, timeout, context)

        if is_bg:
            session = get_session(context, cmd_id)
            pid = getattr(session, "proc", None) and getattr(session.proc, "pid", None)
            metadata = {"command_id": cmd_id, "timed_out": True}
            if pid:
                metadata["pid"] = pid
            return StepResult(
                output=output,
                step_type=StepType.RUN_COMMAND,
                metadata=metadata,
            )

        if output.startswith("Failed to start command:"):
            return StepResult.error_result(output, StepType.RUN_COMMAND)

        output_str = f"Command completed with exit code {exit_code}.\nOutput:\n{output}" if output else f"Command completed with exit code {exit_code}."
        return StepResult(
            output=output_str,
            success=exit_code == 0,
            step_type=StepType.RUN_COMMAND,
            metadata={"exit_code": exit_code, "command": command},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        res = self._validate_args(arguments, context)
        if isinstance(res, StepResult):
            return res
        command, cwd, timeout = res

        cmd_id, is_bg, exit_code, output = await launch_command_async(command, cwd, timeout, context)

        if is_bg:
            session = get_session(context, cmd_id)
            pid = getattr(session, "proc", None) and getattr(session.proc, "pid", None)
            metadata = {"command_id": cmd_id, "timed_out": True}
            if pid:
                metadata["pid"] = pid
            return StepResult(
                output=output,
                step_type=StepType.RUN_COMMAND,
                metadata=metadata,
            )

        if output.startswith("Failed to start command:"):
            return StepResult.error_result(output, StepType.RUN_COMMAND)

        output_str = f"Command completed with exit code {exit_code}.\nOutput:\n{output}" if output else f"Command completed with exit code {exit_code}."
        return StepResult(
            output=output_str,
            success=exit_code == 0,
            step_type=StepType.RUN_COMMAND,
            metadata={"exit_code": exit_code, "command": command},
        )


class SendCommandInputTool(Tool):
    """
    Send text to a running PTY command or interrupt it (Ctrl-C).

    Wraps StatefulTerminal.send_input / interrupt — same capability as
    POST /v1/cascade/{id}/terminal-input and session cancel interrupt.
    """

    def tool_name(self) -> str:
        return "send_command_input"

    def tool_description(self) -> str:
        return (
            "Send input to a command running in the shared terminal, or stop it with Ctrl-C. "
            "Use TerminalId from the run_command timeout message (same value as command_status CommandId). "
            "Set Terminate=true to interrupt a stuck background command so run_command can be used again."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "TerminalId": {
                    "type": "string",
                    "description": (
                        "Session ID of the shared terminal — printed as "
                        "'Terminal session ID: <id>' when run_command times out; "
                        "same as CommandId for command_status."
                    ),
                },
                "Terminate": {
                    "type": "boolean",
                    "description": (
                        "If true, send Ctrl-C (SIGINT) to interrupt the running process. "
                        "Use this when a background command blocks new run_command calls."
                    ),
                    "default": False,
                },
                "Input": {
                    "type": "string",
                    "description": "Text to send to the foreground process (required when Terminate is false).",
                },
                "Submit": {
                    "type": "boolean",
                    "description": "If true (default), append a newline after Input (like pressing Enter).",
                    "default": True,
                },
            },
            "required": ["TerminalId"],
        }

    def _validate_session(self, arguments: dict[str, Any], context: ExecutionContext) -> tuple[str, Any] | StepResult:
        term_id = str(arguments.get("TerminalId") or "").strip()
        if not term_id:
            return StepResult.error_result("TerminalId is required", StepType.SEND_COMMAND_INPUT)

        terminal = getattr(context, "shared_terminal", None)
        if not terminal:
            return StepResult.error_result(
                "No shared terminal (PTY). send_command_input is only available when the "
                "executor attaches a StatefulTerminal.",
                StepType.SEND_COMMAND_INPUT,
            )

        if terminal.id != term_id:
            return StepResult.error_result(
                f"TerminalId mismatch: active terminal is {terminal.id}, got {term_id}.",
                StepType.SEND_COMMAND_INPUT,
            )

        session = get_session(context, term_id)
        if not session:
            return StepResult.error_result(f"Session not found: {term_id}", StepType.SEND_COMMAND_INPUT)

        return term_id, session

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        res = self._validate_session(arguments, context)
        if isinstance(res, StepResult):
            return res
        term_id, session = res

        terminate = bool(arguments.get("Terminate", False))
        text = arguments.get("Input", "")
        submit = bool(arguments.get("Submit", True))

        if terminate:
            session.interrupt()
            if term_id in context.running_commands:
                context.running_commands[term_id]["status"] = "interrupted"
            return StepResult(
                output=(
                    f"Interrupt (Ctrl-C) sent to terminal {term_id}. "
                    "You can use run_command again or command_status to read output."
                ),
                success=True,
                step_type=StepType.SEND_COMMAND_INPUT,
                metadata={"terminal_id": term_id, "action": "interrupt"},
            )

        if not str(text).strip():
            return StepResult.error_result(
                "Input is required when Terminate is false, or set Terminate=true to interrupt.",
                StepType.SEND_COMMAND_INPUT,
            )

        ok, msg = session.send_input(text, submit=submit)
        if not ok:
            return StepResult.error_result(msg, StepType.SEND_COMMAND_INPUT)

        return StepResult(
            output=f"{msg} (terminal {term_id})",
            success=True,
            step_type=StepType.SEND_COMMAND_INPUT,
            metadata={"terminal_id": term_id, "action": "send_input"},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        res = self._validate_session(arguments, context)
        if isinstance(res, StepResult):
            return res
        term_id, session = res

        terminate = bool(arguments.get("Terminate", False))
        text = arguments.get("Input", "")
        submit = bool(arguments.get("Submit", True))

        if terminate:
            await session.async_interrupt()
            if term_id in context.running_commands:
                context.running_commands[term_id]["status"] = "interrupted"
            return StepResult(
                output=(
                    f"Interrupt (Ctrl-C) sent to terminal {term_id}. "
                    "You can use run_command again or command_status to read output."
                ),
                success=True,
                step_type=StepType.SEND_COMMAND_INPUT,
                metadata={"terminal_id": term_id, "action": "interrupt"},
            )

        if not str(text).strip():
            return StepResult.error_result(
                "Input is required when Terminate is false, or set Terminate=true to interrupt.",
                StepType.SEND_COMMAND_INPUT,
            )

        ok, msg = await session.async_send_input(text, submit=submit)
        if not ok:
            return StepResult.error_result(msg, StepType.SEND_COMMAND_INPUT)

        return StepResult(
            output=f"{msg} (terminal {term_id})",
            success=True,
            step_type=StepType.SEND_COMMAND_INPUT,
            metadata={"terminal_id": term_id, "action": "send_input"},
        )


class CommandStatusTool(Tool):
    """
    Check the status of a background command with actual output.

    Implements the core component.
    """

    def tool_name(self) -> str:
        return "command_status"

    def tool_description(self) -> str:
        return (
            "Get the status and output of a previously executed background command by its ID. "
            "Returns actual stdout/stderr output, exit code, and elapsed time."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "CommandId": {
                    "type": "string",
                    "description": "ID of the background command.",
                },
                "WaitDurationSeconds": {
                    "type": "integer",
                    "description": "Seconds to wait before checking status (0-300). Set to 5-15s to avoid spamming token usage on long commands.",
                    "default": 10,
                },
                "OutputCharacterCount": {
                    "type": "integer",
                    "description": "Max output characters to return (default 5000).",
                    "default": 5000,
                },
            },
            "required": ["CommandId"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        cmd_id = arguments.get("CommandId", "")
        max_chars = arguments.get("OutputCharacterCount", 5000)
        wait_seconds = arguments.get("WaitDurationSeconds", 10)

        if not cmd_id:
            return StepResult.error_result("CommandId is required", StepType.COMMAND_STATUS)

        if wait_seconds > 0:
            import time
            time.sleep(min(300, max(0, wait_seconds)))

        session = get_session(context, cmd_id)
        if not session:
            cmd_info = context.running_commands.get(cmd_id)
            if cmd_info:
                elapsed = time.time() - cmd_info.get("start_time", 0)
                return StepResult(
                    output=f"Command {cmd_id}: status={cmd_info.get('status', 'unknown')}, elapsed={elapsed:.1f}s, command={cmd_info.get('command', '')}",
                    step_type=StepType.COMMAND_STATUS,
                )
            return StepResult.error_result(f"Command not found: {cmd_id}", StepType.COMMAND_STATUS)

        status = "done" if session.is_done else "running"
        exit_code = session.exit_code
        elapsed = session.elapsed
        output = session.get_output(max_chars=max_chars)

        if cmd_id in context.running_commands:
            context.running_commands[cmd_id]["status"] = status

        result_lines = []
        if isinstance(session, StatefulTerminalAdapter):
            result_lines.append(f"Terminal {cmd_id}: status={status}, elapsed={elapsed:.1f}s")
        else:
            result_lines.append(f"Command {cmd_id}: status={status}, elapsed={elapsed:.1f}s")

        result_lines.append(f"Command: {session.command}")
        if exit_code is not None:
            result_lines.append(f"Exit code: {exit_code}")
        result_lines.append(f"Output:\n{output}")

        return StepResult(
            output="\n".join(result_lines),
            step_type=StepType.COMMAND_STATUS,
            metadata={"command_id": cmd_id, "status": status, "exit_code": exit_code},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        cmd_id = arguments.get("CommandId", "")
        max_chars = arguments.get("OutputCharacterCount", 5000)
        wait_seconds = arguments.get("WaitDurationSeconds", 10)

        if not cmd_id:
            return StepResult.error_result("CommandId is required", StepType.COMMAND_STATUS)

        if wait_seconds > 0:
            await asyncio.sleep(min(300, max(0, wait_seconds)))

        session = get_session(context, cmd_id)
        if not session:
            cmd_info = context.running_commands.get(cmd_id)
            if cmd_info:
                elapsed = time.time() - cmd_info.get("start_time", 0)
                return StepResult(
                    output=f"Command {cmd_id}: status={cmd_info.get('status', 'unknown')}, elapsed={elapsed:.1f}s, command={cmd_info.get('command', '')}",
                    step_type=StepType.COMMAND_STATUS,
                )
            return StepResult.error_result(f"Command not found: {cmd_id}", StepType.COMMAND_STATUS)

        status = "done" if session.is_done else "running"
        exit_code = session.exit_code
        elapsed = session.elapsed
        output = await session.async_get_output(max_chars=max_chars)

        if cmd_id in context.running_commands:
            context.running_commands[cmd_id]["status"] = status

        result_lines = []
        if isinstance(session, StatefulTerminalAdapter):
            result_lines.append(f"Terminal {cmd_id}: status={status}, elapsed={elapsed:.1f}s")
        else:
            result_lines.append(f"Command {cmd_id}: status={status}, elapsed={elapsed:.1f}s")

        result_lines.append(f"Command: {session.command}")
        if exit_code is not None:
            result_lines.append(f"Exit code: {exit_code}")
        result_lines.append(f"Output:\n{output}")

        return StepResult(
            output="\n".join(result_lines),
            step_type=StepType.COMMAND_STATUS,
            metadata={"command_id": cmd_id, "status": status, "exit_code": exit_code},
        )


TOOLS = [
    RunCommandTool(),
    SendCommandInputTool(),
    CommandStatusTool(),
]
