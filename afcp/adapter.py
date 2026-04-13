import abc
import logging
import os
import signal
import subprocess
import threading
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# Default cap for subprocess wall-clock time (seconds). Override via payload["timeout_seconds"].
DEFAULT_EXECUTE_TIMEOUT_S = 3600

# Hard cap on instruction + context size to avoid huge argv / memory blowups.
MAX_INSTRUCTION_CHARS = 500_000


def _terminate_process_group(
    process: subprocess.Popen,
    *,
    sigterm_wait: float = 10.0,
    sigkill_wait: float = 8.0,
) -> None:
    """
    SIGTERM to the child's process group, then SIGKILL if still alive.
    Requires the child to have been started in its own session (setsid).
    """
    if process.poll() is not None:
        return
    if not hasattr(os, "getpgid"):
        try:
            process.terminate()
            process.wait(timeout=sigterm_wait)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=sigkill_wait)
            except Exception:
                pass
        except Exception:
            pass
        return
    try:
        pgid = os.getpgid(process.pid)
    except (ProcessLookupError, OSError):
        try:
            process.kill()
            process.wait(timeout=sigkill_wait)
        except Exception:
            pass
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=sigterm_wait)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=sigkill_wait)
    except Exception:
        pass


class AgentAdapter(abc.ABC):
    """
    Abstract base class for executing an AFCP task via a specific Agent CLI/API.
    The Sidecar runs this adapter when a task is claimed.
    """

    @abc.abstractmethod
    def target_name(self) -> str:
        """The 'assigned_target' string this adapter resolves to (e.g. 'claw-code')"""
        pass

    @abc.abstractmethod
    def execute(
        self,
        payload: Dict[str, Any],
        working_dir: str,
        task_dir: str,
        *,
        interrupt_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Perform the execution synchronously.
        Returns:
            success (bool): True if the agent run completed in a way that should be recorded as done.
            summary (str): The final summary or text to return to the requester.
            details (dict): exit_code, optional requires_intervention (True => sidecar uses block_task).
        """
        pass


class ClaudeCodeAdapter(AgentAdapter):
    """
    Adapter that executes tasks via 'claw-code' CLI.
    """

    def target_name(self) -> str:
        return "claw-code"

    def execute(
        self,
        payload: Dict[str, Any],
        working_dir: str,
        task_dir: str,
        *,
        interrupt_event: Optional[threading.Event] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        instruction = payload.get("instruction", "")
        if not instruction:
            return False, "No instruction provided.", {
                "exit_code": -1,
                "requires_intervention": False,
            }

        # Format instruction with context files if provided
        context_files = payload.get("context_files", [])
        if context_files:
            instruction += "\n\nContext Files to consider:"
            for cf in context_files:
                instruction += f"\n- {cf}"

        if len(instruction) > MAX_INSTRUCTION_CHARS:
            instruction = instruction[: MAX_INSTRUCTION_CHARS - 3] + "..."
            logger.warning(
                "Instruction truncated to %s characters (MAX_INSTRUCTION_CHARS)",
                MAX_INSTRUCTION_CHARS,
            )

        node_path = "node"
        cli_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "refer/claw-code/dist/cli.mjs",
        )

        cmd = [node_path, cli_path, "-p", "--dangerously-skip-permissions", instruction]
        if not os.path.exists(cli_path):
            cmd = ["claw-code", "-p", "--dangerously-skip-permissions", instruction]

        timeout_s = payload.get("timeout_seconds")
        if timeout_s is None:
            timeout_s = DEFAULT_EXECUTE_TIMEOUT_S
        else:
            try:
                timeout_s = float(timeout_s)
            except (TypeError, ValueError):
                timeout_s = DEFAULT_EXECUTE_TIMEOUT_S

        logger.info("ClaudeCodeAdapter spawning: %s (timeout=%ss)", " ".join(cmd), timeout_s)

        log_path = os.path.join(task_dir, "worker.log")

        try:
            with open(log_path, "w", encoding="utf-8") as log_file:
                # Dynamically load API credentials from Cortex .env and inject for claude-code
                child_env = os.environ.copy()
                try:
                    import dotenv
                    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                    env_path = os.path.join(repo_root, ".env")
                    custom_env = dotenv.dotenv_values(env_path)
                    
                    if "ACTIVE_PROVIDER" in custom_env:
                        provider = custom_env["ACTIVE_PROVIDER"].upper()
                        api_key = custom_env.get(f"{provider}_API_KEY", "")
                        api_base = custom_env.get(f"{provider}_API_BASE", "")
                        model = custom_env.get(f"{provider}_DEFAULT_MODEL", "")
                        
                        api_base = api_base.rstrip("/")
                        if api_base.endswith("/v1"):
                            api_base = api_base[:-3]
                            
                        child_env["CLAUDE_CODE_OPENAI_PROXY"] = "1"
                        child_env["CLAUDE_CODE_OPENAI_BASE_URL"] = api_base
                        child_env["CLAUDE_CODE_OPENAI_API_KEY"] = api_key
                        child_env["OPENAI_API_KEY"] = api_key
                        child_env["ANTHROPIC_API_KEY"] = "anthropic-dummy-key"
                        
                        # Set telemetry disable flags
                        child_env["CLAUDE_CODE_DISABLE_TELEMETRY"] = "1"
                        child_env["CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY"] = "1"
                        child_env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
                        child_env["DO_NOT_TRACK"] = "1"
                        
                        if model:
                            child_env["ANTHROPIC_MODEL"] = model
                            
                        logger.info("Injected %s config into claw-code environment (Model: %s)", provider, model)
                except Exception as e:
                    logger.warning("Failed to inject .env vars for adapter: %s", e)

                popen_kwargs: Dict[str, Any] = {
                    "cwd": working_dir,
                    "stdout": log_file,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "env": child_env,
                }
                if os.name != "nt" and hasattr(os, "setsid"):
                    popen_kwargs["preexec_fn"] = os.setsid

                process = subprocess.Popen(cmd, **popen_kwargs)

                deadline = time.monotonic() + timeout_s
                while True:
                    if interrupt_event is not None and interrupt_event.is_set():
                        logger.warning("ClaudeCodeAdapter interrupted by shutdown")
                        _terminate_process_group(process)
                        return (
                            False,
                            "Execution interrupted by sidecar shutdown. "
                            "See worker.log for partial output.",
                            {
                                "exit_code": -1,
                                "requires_intervention": True,
                                "log_file": log_path,
                                "interrupted": True,
                            },
                        )

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        logger.error("ClaudeCodeAdapter timed out after %ss", timeout_s)
                        _terminate_process_group(process)
                        msg = (
                            f"Subprocess exceeded timeout ({timeout_s}s) and was terminated. "
                            "Check worker.log."
                        )
                        return False, msg, {
                            "exit_code": -1,
                            "requires_intervention": True,
                            "log_file": log_path,
                        }

                    chunk = min(1.0, remaining)
                    try:
                        process.wait(timeout=chunk)
                        exit_code = process.returncode
                        break
                    except subprocess.TimeoutExpired:
                        continue

            out_summary = ""
            try:
                with open(log_path, "r", encoding="utf-8") as f:
                    f.seek(0, os.SEEK_END)
                    file_size = f.tell()
                    read_size = min(4000, file_size)
                    f.seek(max(0, file_size - read_size), os.SEEK_SET)
                    out_summary = f.read()
            except Exception:
                pass

            combined = (
                f"Exit Code: {exit_code}\n\nSTDOUT Snapshot (see worker.log for full details):\n"
                f"{out_summary}"
            )
            success = exit_code == 0
            return success, combined, {
                "exit_code": exit_code,
                "requires_intervention": False,
                "log_file": log_path,
            }

        except Exception as e:
            logger.error("Failed to spawn Claude Code: %s", e)
            return False, f"Exception occurred while spawning worker: {e}", {
                "exit_code": -1,
                "requires_intervention": True,
            }
