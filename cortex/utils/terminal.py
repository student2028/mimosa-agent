"""
Stateful Terminal Session — PTY-based implementation using pexpect.

Similar to node-pty in the Node.js ecosystem, this module uses a real
pseudo-terminal (PTY) to run a persistent bash process. This ensures
full compatibility with programs that require a TTY (e.g. ssh, docker,
interactive installers).

Architecture:
    pexpect.spawn("/bin/bash")
        │
        ├─ Sets a unique, static PS1 prompt marker for reliable detection
        ├─ Strips ANSI escape codes before returning output to the LLM
        └─ Tracks $PWD via the prompt marker for cwd synchronization
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import re
import threading
import time
import uuid

import pexpect


# ── ANSI escape code stripper ──
_ANSI_RE = re.compile(r"""
    \x1b      # ESC character
    (?:
        \[    # CSI sequences: ESC [ ... <letter>
        [0-9;?]*
        [A-Za-z]
      |
        \]    # OSC sequences: ESC ] ... BEL/ST
        .*?
        (?:\x07|\x1b\\)
      |
        [()][AB012]   # Character set selection
      |
        [>=<]         # Keypad mode
    )
""", re.VERBOSE)

# Also strip carriage returns and other control characters that pollute LLM context
_CTRL_RE = re.compile(r'[\x00-\x08\x0e-\x1f]')


def strip_ansi(text: str) -> str:
    """Remove ANSI escape codes and control characters from text."""
    text = _ANSI_RE.sub("", text)
    text = _CTRL_RE.sub("", text)
    # Collapse sequences of blank lines
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text


class StatefulTerminal:
    """
    A persistent interactive terminal session backed by a real PTY (pexpect).

    Similar to node-pty, this creates a pseudo-terminal device so that all
    child programs believe they are running in a real terminal. Environment
    variables, aliases, virtualenvs, and cwd changes persist across calls.

    Key design choices:
    - Uses a unique static PS1 prompt for reliable command-completion detection
    - Strips ANSI codes before returning output (LLMs work best with clean text)
    - Tracks PWD through the prompt to keep cwd synchronized
    """

    # The prompt pattern: __CORTEX_<id>_EXIT_<code>_CWD_<path>__$
    PROMPT_TEMPLATE = "__CORTEX_{id}_EXIT_{code}_CWD_{cwd}__$ "

    def __init__(self, cwd: str, rows: int = 200, cols: int = 200):
        self.id = uuid.uuid4().hex[:12]
        self._cwd = os.path.abspath(cwd)
        self._lock = threading.RLock()
        self._done = False
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix=f"cortex-terminal-{self.id}",
        )

        # The unique prompt string we'll use to detect command completion
        # We use $? and $PWD in PS1 so bash substitutes them after each command
        self._prompt_tag = f"__CORTEX_{self.id}"
        # Raw PS1 that bash will expand (single quotes prevent premature expansion)
        self._ps1 = f"{self._prompt_tag}" + '_EXIT_${?}_CWD_${PWD}__$ '

        # The regex to match the expanded prompt in output
        self._prompt_re = re.compile(
            re.escape(self._prompt_tag) + r'_EXIT_(\d+)_CWD_(.+?)__\$ '
        )

        # Build environment with sandbox Python prepended to PATH
        spawn_env = {**os.environ, "TERM": "dumb", "PAGER": "cat"}
        _sandbox_bin = os.path.expanduser("~/.cortex/sandbox/.venv/bin")
        if os.path.isdir(_sandbox_bin):
            spawn_env["PATH"] = f"{_sandbox_bin}:{spawn_env.get('PATH', '')}"
            spawn_env["VIRTUAL_ENV"] = os.path.expanduser("~/.cortex/sandbox/.venv")

        # Spawn a real PTY bash process
        self.child = pexpect.spawn(
            "/bin/bash",
            args=["--norc", "--noprofile"],
            cwd=self._cwd,
            env=spawn_env,
            encoding="utf-8",
            timeout=30,
            dimensions=(rows, cols),  # like node-pty rows/cols
        )

        # Initialize: set our custom prompt, disable echo
        self.child.sendline(f"export PS1='{self._ps1}'")
        self.child.expect(self._prompt_re, timeout=5)

        self.child.sendline("stty -echo 2>/dev/null")
        self.child.expect(self._prompt_re, timeout=5)

        self.child.sendline("unset HISTFILE")
        self.child.expect(self._prompt_re, timeout=5)

        # State tracking for background commands
        self.bg_command = ""
        self.bg_start_time = 0.0
        self.bg_running = False
        self._bg_output = ""
        self._last_exit_code: int | None = None
        # True only after run_command hit TIMEOUT (background-wait mode); used by interrupt().
        self._awaiting_prompt_after_timeout = False

    def get_cwd(self) -> str:
        """Get the terminal's current working directory."""
        with self._lock:
            return self._cwd

    def terminate(self) -> None:
        """Terminate the terminal session."""
        with self._lock:
            self._done = True
            try:
                if self.child.isalive():
                    self.child.sendline("exit")
                    self.child.close(force=True)
            except (OSError, EOFError):
                pass
            self._executor.shutdown(wait=False, cancel_futures=True)

    def interrupt(self) -> None:
        """Send Ctrl-C (SIGINT) to interrupt any running command in this PTY.

        Foreground ``run_command`` releases the lock while blocked on ``expect``,
        so this can deliver SIGINT without deadlocking. After a *timeout* background
        wait, we may need an extra expect to resync the shell prompt.
        """
        awaiting_timeout = False
        with self._lock:
            try:
                if not self.child.isalive():
                    return
                self._bg_output += "\n(interrupted by user)"
                self.child.sendintr()  # pexpect: sends Ctrl-C
                awaiting_timeout = self._awaiting_prompt_after_timeout
            except (OSError, EOFError):
                return

        if awaiting_timeout:
            try:
                self.child.expect(self._prompt_re, timeout=10)
                raw_output = self.child.before or ""
                with self._lock:
                    self._update_from_prompt()
                    self._bg_output = self._clean_output(raw_output, self.bg_command)
                    self.bg_running = False
                    self._awaiting_prompt_after_timeout = False
            except pexpect.TIMEOUT:
                pass
            except pexpect.EOF:
                with self._lock:
                    self._done = True
                    self.bg_running = False
                    self._awaiting_prompt_after_timeout = False

    def send_input(self, text: str, submit: bool = True) -> tuple[bool, str]:
        """Send input to the currently running PTY command."""
        with self._lock:
            if self._done or not self.child.isalive():
                return False, "Terminal process is closed."
            if not self.bg_running:
                return False, "No interactive command is currently running."
            try:
                if submit:
                    self.child.sendline(text)
                else:
                    self.child.send(text)
                return True, "Input sent to running terminal."
            except (OSError, EOFError) as e:
                return False, f"Failed to send input: {e}"

    def run_command(
        self, cmd: str, explicit_cwd: str = "", timeout: int = 30
    ) -> tuple[int | None, str]:
        """
        Run a command in the persistent PTY shell.

        Args:
            cmd: The command to execute
            explicit_cwd: If provided, cd into this directory first
            timeout: Max seconds to wait before declaring background

        Returns:
            (exit_code, output)
            exit_code is None if the command timed out (still running in background)
        """
        with self._lock:
            if self._done:
                return -1, "Terminal process is closed."

        if self.bg_running:
            exit_code, out, _ = self.check_status()
            if exit_code is None:
                return -1, (
                    "A command is already running in the background. "
                    "You MUST either wait for it using `command_status` tool, "
                    "or stop it using the `send_command_input` tool with `Terminate=True`."
                )

        need_cd = False
        abs_cwd_path = ""
        if explicit_cwd:
            abs_cwd_path = os.path.abspath(explicit_cwd)
            with self._lock:
                current_cwd = self._cwd
            if abs_cwd_path != current_cwd:
                if not os.path.isdir(abs_cwd_path):
                    return -1, f"Directory not found: {abs_cwd_path}"
                need_cd = True

        if need_cd:
            try:
                with self._lock:
                    self.child.sendline(f"cd '{abs_cwd_path}'")
            except (OSError, EOFError):
                return -1, f"Failed to cd into: {abs_cwd_path}"
            try:
                self.child.expect(self._prompt_re, timeout=5)
                raw_cd = self.child.before or ""
                with self._lock:
                    self._update_from_prompt()
                    self._bg_output = self._clean_output(raw_cd, f"cd '{abs_cwd_path}'")
            except pexpect.TIMEOUT:
                return -1, f"Failed to cd into: {abs_cwd_path} (timeout)"
            except pexpect.EOF:
                with self._lock:
                    self._done = True
                    self.bg_running = False
                return -1, "Terminal process exited unexpectedly."
            except (OSError, EOFError):
                return -1, f"Failed to cd into: {abs_cwd_path}"

        with self._lock:
            self.bg_command = cmd
            self.bg_start_time = time.time()
            self.bg_running = True
            self._last_exit_code = None
            self._bg_output = ""
            self._awaiting_prompt_after_timeout = False

            try:
                self.child.sendline(cmd)
            except (OSError, EOFError) as e:
                self.bg_running = False
                return -1, f"Terminal error: {e}"

        # Block on prompt without holding the lock so interrupt() can send SIGINT.
        try:
            self.child.expect(self._prompt_re, timeout=timeout)
            raw_output = self.child.before or ""
            with self._lock:
                self._update_from_prompt()
                self.bg_running = False
                self._awaiting_prompt_after_timeout = False
                clean = self._clean_output(raw_output, cmd)
                return self._last_exit_code, clean
        except pexpect.TIMEOUT:
            raw_so_far = self.child.before or ""
            with self._lock:
                self._bg_output = self._clean_output(raw_so_far, cmd)
                self._awaiting_prompt_after_timeout = True
                return None, self._bg_output
        except pexpect.EOF:
            with self._lock:
                self._done = True
                self.bg_running = False
                self._awaiting_prompt_after_timeout = False
            return -1, "Terminal process exited unexpectedly."
        except (OSError, EOFError) as e:
            with self._lock:
                self.bg_running = False
                self._awaiting_prompt_after_timeout = False
            return -1, f"Terminal error: {e}"

    def check_status(self, max_chars: int = 5000) -> tuple[int | None, str, float]:
        """
        Check the status of a background command.

        Returns:
            (exit_code, output, elapsed_seconds)
            exit_code is None if still running.
        """
        with self._lock:
            elapsed = time.time() - self.bg_start_time if self.bg_start_time else 0.0

            if not self.bg_running:
                out = self._bg_output or "(no output)"
                if len(out) > max_chars:
                    half = max_chars // 2
                    out = out[:half] + f"\n... [{len(out) - max_chars} chars truncated] ...\n" + out[-half:]
                return self._last_exit_code, out, elapsed

            bg_cmd = self.bg_command

        try:
            self.child.expect(self._prompt_re, timeout=0.5)
            raw_output = self.child.before or ""
            with self._lock:
                self._update_from_prompt()
                self.bg_running = False
                self._awaiting_prompt_after_timeout = False
                self._bg_output = self._clean_output(raw_output, bg_cmd)

                out = self._bg_output
                if len(out) > max_chars:
                    half = max_chars // 2
                    out = out[:half] + f"\n... [{len(out) - max_chars} chars truncated] ...\n" + out[-half:]
                return self._last_exit_code, out, elapsed
        except pexpect.TIMEOUT:
            raw_so_far = self.child.before or ""
            with self._lock:
                partial = self._clean_output(raw_so_far, bg_cmd)
                self._bg_output = partial

                out = partial or "(still running, no output yet)"
                if len(out) > max_chars:
                    half = max_chars // 2
                    out = out[:half] + f"\n... [{len(out) - max_chars} chars truncated] ...\n" + out[-half:]
                return None, out, elapsed
        except pexpect.EOF:
            with self._lock:
                self._done = True
                self.bg_running = False
                self._awaiting_prompt_after_timeout = False
            return -1, "Terminal process exited.", elapsed

    async def get_cwd_async(self) -> str:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self.get_cwd)

    async def run_command_async(
        self, cmd: str, explicit_cwd: str = "", timeout: int = 30
    ) -> tuple[int | None, str]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self.run_command, cmd, explicit_cwd, timeout
        )

    async def check_status_async(
        self, max_chars: int = 5000
    ) -> tuple[int | None, str, float]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self.check_status, max_chars
        )

    async def interrupt_async(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._executor, self.interrupt)

    async def send_input_async(self, text: str, submit: bool = True) -> tuple[bool, str]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self.send_input, text, submit)

    async def terminate_async(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._executor, self.terminate)

    def _update_from_prompt(self) -> None:
        """Extract exit code and cwd from the last matched prompt."""
        match = self.child.match
        if match:
            try:
                self._last_exit_code = int(match.group(1))
            except (ValueError, IndexError):
                self._last_exit_code = 0
            try:
                new_cwd = match.group(2).strip()
                if new_cwd:
                    with self._lock:
                        self._cwd = new_cwd
            except IndexError:
                pass

    def _clean_output(self, raw: str, cmd: str) -> str:
        """
        Clean raw PTY output for LLM consumption:
        1. Strip ANSI escape codes
        2. Remove the echoed command line (first line)
        3. Truncate if too long
        """
        cleaned = strip_ansi(raw)

        # The PTY often echoes the command back as the first line — remove it
        lines = cleaned.split("\n")
        if lines and cmd.strip() in lines[0]:
            lines = lines[1:]
        cleaned = "\n".join(lines).strip()

        # Hard truncation for very long outputs
        max_output = 15000
        if len(cleaned) > max_output:
            half = max_output // 2
            cleaned = (
                cleaned[:half]
                + f"\n... [{len(cleaned) - max_output} chars truncated] ...\n"
                + cleaned[-half:]
            )

        return cleaned
