"""
Background process management for command tools.
"""

import asyncio
import inspect
import os
import subprocess
import threading
import time
import uuid
import logging
from collections.abc import Callable
from typing import Any
from cortex.tools.base import ExecutionContext
from cortex.utils.command_session import AbstractCommandSession

logger = logging.getLogger(__name__)

# ── Pre-configured Python sandbox (UV venv) ──
SANDBOX_VENV = os.path.expanduser("~/.cortex/sandbox/.venv")

def build_command_env() -> dict[str, str]:
    env = {**os.environ, "PAGER": "cat"}
    venv_bin = os.path.join(SANDBOX_VENV, "bin")
    if os.path.isdir(venv_bin):
        env["PATH"] = f"{venv_bin}:{env.get('PATH', '')}"
        env["VIRTUAL_ENV"] = SANDBOX_VENV
    return env

class BackgroundCommand(AbstractCommandSession):
    def __init__(self, command: str, cwd: str, proc: subprocess.Popen):
        self._command = command
        self.cwd = cwd
        self.proc = proc
        self.start_time = time.time()
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self._lock = threading.Lock()
        self._done = False
        self._stdout_thread = threading.Thread(target=self._read_stream, args=(proc.stdout, self.stdout_lines), daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stream, args=(proc.stderr, self.stderr_lines), daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    @property
    def command(self) -> str: return self._command
    
    def _read_stream(self, stream, target_list: list[str]) -> None:
        try:
            for line in stream:
                with self._lock:
                    target_list.append(line)
        except (OSError, ValueError):
            pass

    @property
    def is_done(self) -> bool:
        if self._done: return True
        if self.proc.poll() is not None:
            self._done = True
            return True
        return False

    @property
    def exit_code(self) -> int | None: return self.proc.poll()
    @property
    def elapsed(self) -> float: return time.time() - self.start_time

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
        try: self.proc.kill()
        except OSError: pass

class AsyncBackgroundCommand(AbstractCommandSession):
    def __init__(self, command: str, cwd: str, proc: asyncio.subprocess.Process, stdout_task: asyncio.Task, stderr_task: asyncio.Task):
        self._command = command
        self.cwd = cwd
        self.proc = proc
        self.start_time = time.time()
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self._lock = threading.Lock()
        self._stdout_task = stdout_task
        self._stderr_task = stderr_task

    @property
    def command(self) -> str: return self._command

    async def read_stream(self, stream, target_list: list[str]) -> None:
        try:
            while True:
                line = await stream.readline()
                if not line: break
                with self._lock:
                    target_list.append(line.decode("utf-8", errors="replace"))
        except (OSError, ValueError): pass

    @property
    def is_done(self) -> bool: return self.proc.returncode is not None
    @property
    def exit_code(self) -> int | None: return self.proc.returncode
    @property
    def elapsed(self) -> float: return time.time() - self.start_time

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
        try: self.proc.kill()
        except OSError: pass

def get_background_process(context: ExecutionContext, cmd_id: str) -> BackgroundCommand | AsyncBackgroundCommand | None:
    return context.background_processes.get(cmd_id)

def set_background_process(context: ExecutionContext, cmd_id: str, proc: BackgroundCommand | AsyncBackgroundCommand) -> None:
    context.background_processes[cmd_id] = proc

async def _await_waiter(waiter: Callable[[], Any]) -> int | None:
    """Run sync or async waiter and normalize to exit code."""
    if inspect.iscoroutinefunction(waiter):
        return await waiter()
    result = waiter()
    if inspect.isawaitable(result):
        return await result
    return result


def spawn_background_watcher(
    context: ExecutionContext,
    cmd_id: str,
    waiter: Callable[[], Any],
) -> None:
    session = context.metadata.get("cascade_session")
    if not session:
        return
    cascade_id = session.cascade_id
    agent_id = session.agent_id
    hook = context.metadata.get("background_complete_hook")

    async def _watcher() -> None:
        try:
            exit_code = await _await_waiter(waiter)
            if hook is not None:
                await hook(
                    cmd_id=cmd_id,
                    exit_code=exit_code,
                    cascade_id=cascade_id,
                    agent_id=agent_id,
                )
        except Exception as e:
            logger.error("Failed to notify agent of background task completion: %s", e)

    def _run_watcher() -> None:
        asyncio.run(_watcher())

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_watcher())
    except RuntimeError:
        threading.Thread(target=_run_watcher, daemon=True).start()

class StatefulTerminalAdapter(AbstractCommandSession):
    def __init__(self, terminal): self.terminal = terminal
    @property
    def command(self) -> str: return getattr(self.terminal, "bg_command", "") or ""
    @property
    def is_done(self) -> bool:
        exit_code, _, _ = self.terminal.check_status(max_chars=1)
        return exit_code is not None
    @property
    def exit_code(self) -> int | None:
        exit_code, _, _ = self.terminal.check_status(max_chars=1)
        return exit_code
    @property
    def elapsed(self) -> float:
        _, _, elapsed = self.terminal.check_status(max_chars=1)
        return elapsed
    def get_output(self, max_chars: int = 5000) -> str:
        _, output, _ = self.terminal.check_status(max_chars=max_chars)
        return output
    async def async_get_output(self, max_chars: int = 5000) -> str:
        _, output, _ = await self.terminal.check_status_async(max_chars=max_chars)
        return output
    def kill(self) -> None: pass
    def interrupt(self) -> None: self.terminal.interrupt()
    async def async_interrupt(self) -> None: await self.terminal.interrupt_async()
    def send_input(self, text: str, submit: bool = True) -> tuple[bool, str]: return self.terminal.send_input(text, submit=submit)
    async def async_send_input(self, text: str, submit: bool = True) -> tuple[bool, str]: return await self.terminal.send_input_async(text, submit=submit)

def get_session(context: ExecutionContext, cmd_id: str) -> AbstractCommandSession | None:
    terminal = getattr(context, "shared_terminal", None)
    if terminal and terminal.id == cmd_id: return StatefulTerminalAdapter(terminal)
    return context.background_processes.get(cmd_id)

def _get_new_cmd_id(context: ExecutionContext) -> str:
    sess = context.metadata.get("cascade_session")
    cid = sess.cascade_id if sess else "local"
    return f"{cid}/task-{uuid.uuid4().hex[:6]}"

def launch_command_sync(command: str, cwd: str, timeout: int, context: ExecutionContext) -> tuple[str, bool, int | None, str]:
    terminal = getattr(context, "shared_terminal", None)
    if terminal:
        terminal.bg_command = command
        exit_code, output = terminal.run_command(command, explicit_cwd=cwd, timeout=timeout)
        if exit_code is None:
            cmd_id = terminal.id
            context.running_commands[cmd_id] = {"command": command, "cwd": terminal.get_cwd(), "start_time": terminal.bg_start_time, "status": "running"}
            return cmd_id, True, None, f"Command timed out after {timeout}s, running in background in PTY.\nTerminal ID: {cmd_id}\nOutput so far:\n{output}"
        return terminal.id, False, exit_code, output

    cmd_id = _get_new_cmd_id(context)
    env = build_command_env()
    try:
        proc = subprocess.Popen(command, shell=True, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    except Exception as e:
        return cmd_id, False, 1, f"Failed to start command: {e}"

    bg_cmd = BackgroundCommand(command, cwd, proc)

    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        context.background_processes[cmd_id] = bg_cmd
        context.running_commands[cmd_id] = {"status": "running", "start_time": bg_cmd.start_time, "command": command, "pid": proc.pid}
        spawn_background_watcher(context, cmd_id, proc.wait)
        early_output = bg_cmd.get_output(max_chars=2000)
        return cmd_id, True, None, f"Command timed out after {timeout}s, running in background.\nBackground command ID: {cmd_id} (PID: {proc.pid})\nEarly output:\n{early_output}"
    except (OSError, subprocess.SubprocessError) as e:
        proc.kill()
        return cmd_id, False, 1, f"Command failed: {e}"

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
    return cmd_id, False, exit_code, output

async def launch_command_async(command: str, cwd: str, timeout: int, context: ExecutionContext) -> tuple[str, bool, int | None, str]:
    terminal = getattr(context, "shared_terminal", None)
    if terminal:
        terminal.bg_command = command
        exit_code, output = await terminal.run_command_async(command, explicit_cwd=cwd, timeout=timeout)
        if exit_code is None:
            cmd_id = terminal.id
            context.running_commands[cmd_id] = {"command": command, "cwd": terminal.get_cwd(), "start_time": terminal.bg_start_time, "status": "running"}
            return cmd_id, True, None, f"Command timed out after {timeout}s, running in background in PTY.\nTerminal ID: {cmd_id}\nOutput so far:\n{output}"
        return terminal.id, False, exit_code, output

    cmd_id = _get_new_cmd_id(context)
    env = build_command_env()
    try:
        proc = await asyncio.create_subprocess_shell(command, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
    except Exception as e:
        return cmd_id, False, 1, f"Failed to start command: {e}"

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        stdout = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
        stderr = stderr_bytes.decode("utf-8", errors="replace") if stderr_bytes else ""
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
        return cmd_id, False, proc.returncode, output
    except asyncio.TimeoutError:
        stdout_task = asyncio.create_task(asyncio.sleep(0))
        stderr_task = asyncio.create_task(asyncio.sleep(0))
        bg_cmd = AsyncBackgroundCommand(command, cwd, proc, stdout_task, stderr_task)
        stdout_task.cancel()
        stderr_task.cancel()
        bg_cmd._stdout_task = asyncio.create_task(bg_cmd.read_stream(proc.stdout, bg_cmd.stdout_lines))
        bg_cmd._stderr_task = asyncio.create_task(bg_cmd.read_stream(proc.stderr, bg_cmd.stderr_lines))
        
        context.background_processes[cmd_id] = bg_cmd
        context.running_commands[cmd_id] = {"status": "running", "start_time": bg_cmd.start_time, "command": command, "pid": proc.pid}

        async def waiter():
            await proc.wait()
            return proc.returncode
        spawn_background_watcher(context, cmd_id, waiter)
        return cmd_id, True, None, f"Command timed out after {timeout}s, running in background.\nBackground command ID: {cmd_id} (PID: {proc.pid})\nEarly output:\n{bg_cmd.get_output(max_chars=2000)}"

