"""
Command tools — run_command, command_status, send_command_input.

Implements RunCommandStringConverter / CommandStatusToolConverter in the core engine.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import threading
import time
import uuid
import logging
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.tools.bash_guard import audit_bash_command

logger = logging.getLogger(__name__)


# ── Pre-configured Python sandbox (UV venv) ──
_SANDBOX_VENV = os.path.expanduser("~/.cortex/sandbox/.venv")


def _build_command_env() -> dict[str, str]:
    """Build environment dict with sandbox Python prepended to PATH.

    If the sandbox venv exists, its bin/ directory is prepended so that
    ``python``, ``python3`` and all installed CLI tools resolve to the
    sandbox first.  This gives the agent a rich, pre-configured Python
    environment (pandas, numpy, polars, matplotlib, etc.) without needing
    to ``pip install`` anything at runtime.
    """
    env = {**os.environ, "PAGER": "cat"}
    venv_bin = os.path.join(_SANDBOX_VENV, "bin")
    if os.path.isdir(venv_bin):
        env["PATH"] = f"{venv_bin}:{env.get('PATH', '')}"
        env["VIRTUAL_ENV"] = _SANDBOX_VENV
    return env


class _BackgroundCommand:
    """Track a background command with real-time output capture."""

    def __init__(self, command: str, cwd: str, proc: subprocess.Popen):
        self.command = command
        self.cwd = cwd
        self.proc = proc
        self.start_time = time.time()
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self._lock = threading.Lock()
        self._done = False

        # Threads to capture output in background
        self._stdout_thread = threading.Thread(target=self._read_stream, args=(proc.stdout, self.stdout_lines), daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stream, args=(proc.stderr, self.stderr_lines), daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stream(self, stream, target_list: list[str]) -> None:
        """Continuously read from a stream into a list."""
        try:
            for line in stream:
                with self._lock:
                    target_list.append(line)
        except (OSError, ValueError):
            pass

    @property
    def is_done(self) -> bool:
        if self._done:
            return True
        if self.proc.poll() is not None:
            self._done = True
            return True
        return False

    @property
    def exit_code(self) -> int | None:
        return self.proc.poll()

    @property
    def elapsed(self) -> float:
        return time.time() - self.start_time

    def get_output(self, max_chars: int = 5000) -> str:
        """Get accumulated output, most recent lines first priority."""
        with self._lock:
            stdout = "".join(self.stdout_lines)
            stderr = "".join(self.stderr_lines)

        parts = []
        if stdout:
            if len(stdout) > max_chars:
                stdout = "..." + stdout[-(max_chars):]
            parts.append(stdout)
        if stderr:
            if len(stderr) > 2000:
                stderr = "..." + stderr[-2000:]
            parts.append(f"[stderr]\n{stderr}")
        return "\n".join(parts) if parts else "(no output yet)"

    def kill(self) -> None:
        """Kill the background process."""
        try:
            self.proc.kill()
        except OSError:
            pass


# Global registry for background commands
_background_commands: dict[str, _BackgroundCommand] = {}


def _normalize_command_for_guard(command: str) -> str:
    return command.strip()


def _resolve_guard_path(path_token: str, cwd: str) -> str:
    expanded = os.path.expandvars(os.path.expanduser(path_token))
    if os.path.isabs(expanded):
        return os.path.abspath(expanded)
    return os.path.abspath(os.path.join(cwd, expanded))


def _is_within_any_workspace(path: str, workspace_paths: list[str]) -> bool:
    if not workspace_paths:
        return True
    abs_path = os.path.abspath(path)
    for workspace in workspace_paths:
        abs_workspace = os.path.abspath(workspace)
        try:
            if os.path.commonpath([abs_path, abs_workspace]) == abs_workspace:
                return True
        except ValueError:
            continue
    return False


def _extract_wrapped_shell_command(tokens: list[str]) -> str | None:
    if not tokens:
        return None

    idx = 0
    if tokens[0] == "env":
        idx = 1
        while idx < len(tokens) and "=" in tokens[idx] and not tokens[idx].startswith("-"):
            idx += 1
        if idx >= len(tokens):
            return None

    exe = os.path.basename(tokens[idx])
    if exe in {"bash", "sh", "zsh"}:
        for i in range(idx + 1, len(tokens) - 1):
            if tokens[i] in {"-c", "-lc"}:
                return tokens[i + 1]
    return None


def _check_delete_guard(
    command: str, cwd: str, workspace_paths: list[str]
) -> str | None:
    """
    Return a human-readable block reason for destructive deletes outside the
    workspace, or None when the command is allowed.
    """
    normalized = _normalize_command_for_guard(command)
    if not normalized:
        return None

    try:
        tokens = shlex.split(normalized, posix=True)
    except ValueError:
        # If we cannot parse safely, don't over-block normal shell usage.
        return None

    wrapped = _extract_wrapped_shell_command(tokens)
    if wrapped:
        return _check_delete_guard(wrapped, cwd, workspace_paths)

    if not tokens:
        return None

    executable = os.path.basename(tokens[0])

    if executable == "rm":
        target_tokens = []
        after_double_dash = False
        for token in tokens[1:]:
            if token == "--":
                after_double_dash = True
                continue
            if not after_double_dash and token.startswith("-"):
                continue
            target_tokens.append(token)

        for target in target_tokens:
            resolved = _resolve_guard_path(target, cwd)
            if not _is_within_any_workspace(resolved, workspace_paths):
                return (
                    f"Blocked destructive delete outside workspace: '{target}' "
                    f"resolves to '{resolved}'."
                )

    if executable == "find" and "-delete" in tokens[1:]:
        search_roots: list[str] = []
        for token in tokens[1:]:
            if token in {"-delete", "!", "(", ")"}:
                break
            if token.startswith("-"):
                break
            search_roots.append(token)

        if not search_roots:
            search_roots = ["."]

        for root in search_roots:
            resolved = _resolve_guard_path(root, cwd)
            if not _is_within_any_workspace(resolved, workspace_paths):
                return (
                    f"Blocked destructive delete outside workspace: find root '{root}' "
                    f"resolves to '{resolved}'."
                )

    return None


class _AsyncBackgroundCommand:
    """Track an asyncio background command with real-time output capture."""

    def __init__(
        self,
        command: str,
        cwd: str,
        proc: asyncio.subprocess.Process,
        stdout_task: asyncio.Task,
        stderr_task: asyncio.Task,
    ):
        self.command = command
        self.cwd = cwd
        self.proc = proc
        self.start_time = time.time()
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self._lock = threading.Lock()
        self._stdout_task = stdout_task
        self._stderr_task = stderr_task

    async def read_stream(self, stream, target_list: list[str]) -> None:
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                with self._lock:
                    target_list.append(line.decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            pass

    @property
    def is_done(self) -> bool:
        return self.proc.returncode is not None

    @property
    def exit_code(self) -> int | None:
        return self.proc.returncode

    @property
    def elapsed(self) -> float:
        return time.time() - self.start_time

    def get_output(self, max_chars: int = 5000) -> str:
        with self._lock:
            stdout = "".join(self.stdout_lines)
            stderr = "".join(self.stderr_lines)

        parts = []
        if stdout:
            if len(stdout) > max_chars:
                stdout = "..." + stdout[-max_chars:]
            parts.append(stdout)
        if stderr:
            if len(stderr) > 2000:
                stderr = "..." + stderr[-2000:]
            parts.append(f"[stderr]\n{stderr}")
        return "\n".join(parts) if parts else "(no output yet)"

    def kill(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass


def _spawn_background_watcher(
    context: ExecutionContext,
    cmd_id: str,
    waiter_coro
) -> None:
    """Spawn an async task to watch for command completion and wake up the agent."""
    session = context.metadata.get("cascade_session")
    if not session:
        return
        
    cascade_id = session.cascade_id
    agent_id = session.agent_id
    
    async def _watcher():
        try:
            exit_code = await waiter_coro()
            from cortex.core.scheduler import trigger_headless_agent_run
            from host.app_state import get_mimosa_state
            
            agent_prompt = f"[Background Task {cmd_id} Completed]\nExit Code: {exit_code}\nUse command_status to view the full output."
            system_prompt_append = "You are awakened by a background task completion."
            
            await trigger_headless_agent_run(
                cascade_id=cascade_id,
                agent_id=agent_id,
                prompt=agent_prompt,
                system_prompt_append=system_prompt_append,
                resolve_state=get_mimosa_state,
            )
        except Exception as e:
            logger.error(f"Failed to notify agent of background task completion: {e}")

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_watcher())
    except RuntimeError:
        pass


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

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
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

        # ── Use StatefulTerminal (PTY) if available ──
        terminal = getattr(context, "shared_terminal", None)
        if terminal:
            exit_code, output = terminal.run_command(command, explicit_cwd=cwd, timeout=timeout)

            if exit_code is None:
                # Command timed out -> running in background
                cmd_id = terminal.id
                context.running_commands[cmd_id] = {
                    "command": command,
                    "cwd": terminal.get_cwd(),
                    "start_time": terminal.bg_start_time,
                    "status": "running",
                }
                return StepResult(
                    output=(
                        f"Command timed out after {timeout}s, running in background.\n"
                        f"Terminal session ID: {cmd_id}\n"
                        f"Early output:\n{output}"
                    ),
                    step_type=StepType.RUN_COMMAND,
                    metadata={"command_id": cmd_id, "timed_out": True},
                )

            return StepResult(
                output=f"Command completed with exit code {exit_code}.\nOutput:\n{output}" if output else f"Command completed with exit code {exit_code}.",
                success=exit_code == 0,
                step_type=StepType.RUN_COMMAND,
                metadata={"exit_code": exit_code, "command": command},
            )

        # ── Fallback: subprocess (no PTY) ──
        if not os.path.isdir(cwd):
            return StepResult.error_result(f"Cwd not found: {cwd}", StepType.RUN_COMMAND)

        try:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=_build_command_env(),
            )
        except OSError as e:
            return StepResult.error_result(f"Failed to start command: {e}", StepType.RUN_COMMAND)

        bg_cmd = _BackgroundCommand(command, cwd, proc)

        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            cmd_id = f"cmd_{uuid.uuid4().hex[:12]}"
            _background_commands[cmd_id] = bg_cmd
            context.running_commands[cmd_id] = {
                "command": command, "cwd": cwd,
                "start_time": bg_cmd.start_time, "status": "running", "pid": proc.pid,
            }
            early_output = bg_cmd.get_output(max_chars=2000)
            return StepResult(
                output=(
                    f"Command timed out after {timeout}s, running in background.\n"
                    f"Background command ID: {cmd_id} (PID: {proc.pid})\n"
                    f"Early output:\n{early_output}"
                ),
                step_type=StepType.RUN_COMMAND,
                metadata={"command_id": cmd_id, "timed_out": True, "pid": proc.pid},
            )
        except (OSError, subprocess.SubprocessError) as e:
            proc.kill()
            return StepResult.error_result(f"Command failed: {e}", StepType.RUN_COMMAND)

        bg_cmd._stdout_thread.join(timeout=2)
        bg_cmd._stderr_thread.join(timeout=2)

        stdout = "".join(bg_cmd.stdout_lines)
        stderr = "".join(bg_cmd.stderr_lines)
        exit_code = proc.returncode

        output_parts = []
        if stdout:
            if len(stdout) > 10000:
                stdout = stdout[:5000] + f"\n... [{len(stdout) - 10000} chars truncated] ...\n" + stdout[-5000:]
            output_parts.append(stdout)
        if stderr:
            if len(stderr) > 5000:
                stderr = stderr[:2500] + f"\n... [{len(stderr) - 5000} chars truncated] ...\n" + stderr[-2500:]
            output_parts.append(f"[stderr]\n{stderr}")

        output = "\n".join(output_parts) or "(no output)"

        return StepResult(
            output=f"Command completed with exit code {exit_code}.\nOutput:\n{output}",
            success=exit_code == 0,
            step_type=StepType.RUN_COMMAND,
            metadata={"exit_code": exit_code, "command": command},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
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
        if terminal:
            exit_code, output = await terminal.run_command_async(command, cwd, timeout)
            if exit_code is None:
                cmd_id = terminal.id
                context.running_commands[cmd_id] = {
                    "command": command,
                    "cwd": await terminal.get_cwd_async(),
                    "start_time": terminal.bg_start_time,
                    "status": "running",
                }
                
                async def _wait_term():
                    while True:
                        code, _, _ = await terminal.check_status_async(max_chars=1)
                        if code is not None:
                            return code
                        await asyncio.sleep(2)
                _spawn_background_watcher(context, cmd_id, _wait_term)
                
                return StepResult(
                    output=(
                        f"Command timed out after {timeout}s, running in background.\n"
                        f"Terminal session ID: {cmd_id}\n"
                        f"Early output:\n{output}"
                    ),
                    step_type=StepType.RUN_COMMAND,
                    metadata={"command_id": cmd_id, "timed_out": True},
                )

            return StepResult(
                output=(
                    f"Command completed with exit code {exit_code}.\nOutput:\n{output}"
                    if output
                    else f"Command completed with exit code {exit_code}."
                ),
                success=exit_code == 0,
                step_type=StepType.RUN_COMMAND,
                metadata={"exit_code": exit_code, "command": command},
            )

        if not os.path.isdir(cwd):
            return StepResult.error_result(f"Cwd not found: {cwd}", StepType.RUN_COMMAND)

        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_build_command_env(),
            )
        except OSError as e:
            return StepResult.error_result(
                f"Failed to start command: {e}", StepType.RUN_COMMAND
            )

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            stdout_text = stdout.decode("utf-8", errors="replace") if stdout else ""
            stderr_text = stderr.decode("utf-8", errors="replace") if stderr else ""
            exit_code = proc.returncode
            output_parts = []
            if stdout_text:
                if len(stdout_text) > 10000:
                    stdout_text = (
                        stdout_text[:5000]
                        + f"\n... [{len(stdout_text) - 10000} chars truncated] ...\n"
                        + stdout_text[-5000:]
                    )
                output_parts.append(stdout_text)
            if stderr_text:
                if len(stderr_text) > 5000:
                    stderr_text = (
                        stderr_text[:2500]
                        + f"\n... [{len(stderr_text) - 5000} chars truncated] ...\n"
                        + stderr_text[-2500:]
                    )
                output_parts.append(f"[stderr]\n{stderr_text}")
            output = "\n".join(output_parts) or "(no output)"
            return StepResult(
                output=f"Command completed with exit code {exit_code}.\nOutput:\n{output}",
                success=exit_code == 0,
                step_type=StepType.RUN_COMMAND,
                metadata={"exit_code": exit_code, "command": command},
            )
        except asyncio.TimeoutError:
            cmd_id = f"cmd_{uuid.uuid4().hex[:12]}"
            stdout_task = asyncio.create_task(asyncio.sleep(0))
            stderr_task = asyncio.create_task(asyncio.sleep(0))
            bg_cmd = _AsyncBackgroundCommand(command, cwd, proc, stdout_task, stderr_task)
            stdout_task.cancel()
            stderr_task.cancel()
            bg_cmd._stdout_task = asyncio.create_task(
                bg_cmd.read_stream(proc.stdout, bg_cmd.stdout_lines)
            )
            bg_cmd._stderr_task = asyncio.create_task(
                bg_cmd.read_stream(proc.stderr, bg_cmd.stderr_lines)
            )
            _background_commands[cmd_id] = bg_cmd
            context.running_commands[cmd_id] = {
                "command": command,
                "cwd": cwd,
                "start_time": bg_cmd.start_time,
                "status": "running",
                "pid": proc.pid,
            }
            await asyncio.sleep(0)
            
            async def _wait_proc():
                await proc.wait()
                return proc.returncode
            _spawn_background_watcher(context, cmd_id, _wait_proc)
            
            early_output = bg_cmd.get_output(max_chars=2000)
            return StepResult(
                output=(
                    f"Command timed out after {timeout}s, running in background.\n"
                    f"Background command ID: {cmd_id} (PID: {proc.pid})\n"
                    f"Early output:\n{early_output}"
                ),
                step_type=StepType.RUN_COMMAND,
                metadata={"command_id": cmd_id, "timed_out": True, "pid": proc.pid},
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

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        term_id = str(arguments.get("TerminalId") or "").strip()
        terminate = bool(arguments.get("Terminate", False))
        text = arguments.get("Input", "")
        submit = bool(arguments.get("Submit", True))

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

        if terminate:
            terminal.interrupt()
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

        ok, msg = terminal.send_input(text, submit=submit)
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
        term_id = str(arguments.get("TerminalId") or "").strip()
        terminate = bool(arguments.get("Terminate", False))
        text = arguments.get("Input", "")
        submit = bool(arguments.get("Submit", True))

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

        if terminate:
            await terminal.interrupt_async()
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

        ok, msg = await terminal.send_input_async(text, submit=submit)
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

        # ── Check StatefulTerminal first ──
        terminal = getattr(context, "shared_terminal", None)
        if terminal and terminal.id == cmd_id:
            exit_code, output, elapsed = terminal.check_status(max_chars=max_chars)
            status = "done" if exit_code is not None else "running"
            if cmd_id in context.running_commands:
                context.running_commands[cmd_id]["status"] = status
            result_lines = [
                f"Terminal {cmd_id}: status={status}, elapsed={elapsed:.1f}s",
                f"Command: {terminal.bg_command}",
            ]
            if exit_code is not None:
                result_lines.append(f"Exit code: {exit_code}")
            result_lines.append(f"Output:\n{output}")
            return StepResult(
                output="\n".join(result_lines),
                step_type=StepType.COMMAND_STATUS,
                metadata={"command_id": cmd_id, "status": status, "exit_code": exit_code},
            )

        # ── Fallback: legacy background commands ──
        bg_cmd = _background_commands.get(cmd_id)
        if not bg_cmd:
            cmd_info = context.running_commands.get(cmd_id)
            if cmd_info:
                elapsed = time.time() - cmd_info.get("start_time", 0)
                return StepResult(
                    output=f"Command {cmd_id}: status={cmd_info.get('status', 'unknown')}, elapsed={elapsed:.1f}s, command={cmd_info.get('command', '')}",
                    step_type=StepType.COMMAND_STATUS,
                )
            return StepResult.error_result(f"Command not found: {cmd_id}", StepType.COMMAND_STATUS)

        status = "done" if bg_cmd.is_done else "running"
        exit_code = bg_cmd.exit_code
        elapsed = bg_cmd.elapsed
        output = bg_cmd.get_output(max_chars=max_chars)

        if cmd_id in context.running_commands:
            context.running_commands[cmd_id]["status"] = status

        result_lines = [
            f"Command {cmd_id}: status={status}, elapsed={elapsed:.1f}s",
            f"Command: {bg_cmd.command}",
        ]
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

        terminal = getattr(context, "shared_terminal", None)
        if terminal and terminal.id == cmd_id:
            exit_code, output, elapsed = await terminal.check_status_async(
                max_chars=max_chars
            )
            status = "done" if exit_code is not None else "running"
            if cmd_id in context.running_commands:
                context.running_commands[cmd_id]["status"] = status
            result_lines = [
                f"Terminal {cmd_id}: status={status}, elapsed={elapsed:.1f}s",
                f"Command: {terminal.bg_command}",
            ]
            if exit_code is not None:
                result_lines.append(f"Exit code: {exit_code}")
            result_lines.append(f"Output:\n{output}")
            return StepResult(
                output="\n".join(result_lines),
                step_type=StepType.COMMAND_STATUS,
                metadata={"command_id": cmd_id, "status": status, "exit_code": exit_code},
            )

        return await asyncio.to_thread(self.execute, arguments, context)


TOOLS = [
    RunCommandTool(),
    SendCommandInputTool(),
    CommandStatusTool(),
]
