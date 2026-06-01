"""
Stop hooks — external interceptors before tool execution (Claude Code stopHooks-style).

Workspace file ``cortex_hook.sh`` or config ``stop_hook_cmd`` runs before each tool;
exit 0 allows the tool; non-zero blocks and surfaces stderr to the model.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

HOOK_ENV_TOOL = "CORTEX_TOOL_NAME"
HOOK_ENV_ARGS = "CORTEX_TOOL_ARGS"
HOOK_ENV_WORKSPACE = "CORTEX_WORKSPACE"


def resolve_stop_hook_path(
    workspace_paths: list[str],
    *,
    cwd: str | None = None,
) -> str | None:
    """Return path to ``cortex_hook.sh`` if it exists under a workspace or cwd."""
    for wp in workspace_paths or []:
        p = Path(wp).expanduser() / "cortex_hook.sh"
        if p.is_file():
            return str(p.resolve())
    base = Path(cwd or os.getcwd())
    p = base / "cortex_hook.sh"
    if p.is_file():
        return str(p.resolve())
    return None


def run_stop_hook(
    hook_argv: list[str],
    tool_name: str,
    arguments: dict[str, Any],
    *,
    workspace: str,
    timeout_seconds: int = 120,
) -> tuple[int, str, str]:
    """
    Run the stop hook. Returns (exit_code, stdout, stderr).

    stderr is surfaced to the model when exit_code != 0.
    """
    env = os.environ.copy()
    env[HOOK_ENV_TOOL] = tool_name
    env[HOOK_ENV_ARGS] = json.dumps(arguments, ensure_ascii=False)
    env[HOOK_ENV_WORKSPACE] = workspace

    try:
        proc = subprocess.run(
            hook_argv,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=env,
            cwd=workspace,
        )
        out = proc.stdout or ""
        err = proc.stderr or ""
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        return 124, "", f"Stop hook timed out after {timeout_seconds}s"
    except OSError as e:
        return 1, "", str(e)


def build_hook_argv(stop_hook_cmd: str | None, resolved_script: str | None) -> list[str] | None:
    """Build argv for the hook: explicit command wins, else bash + script path."""
    if stop_hook_cmd and stop_hook_cmd.strip():
        cmd = stop_hook_cmd.strip()
        return shlex.split(cmd)
    if resolved_script:
        return ["/bin/bash", resolved_script]
    return None


def format_hook_block_message(stderr: str) -> str:
    err = (stderr or "").strip() or "(no stderr)"
    return f"Action Blocked by System Hook: {err}"


# ── Built-in Danger Detection (Claude Code stopHooks-inspired) ──

import re

# Patterns that should NEVER be auto-executed without explicit user confirmation.
# Each tuple: (compiled_regex, human-readable description)
_DANGER_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\brm\s+(-[a-zA-Z]*f[a-zA-Z]*\s+|--force\s+).*(/|~|\$HOME|\*)", re.IGNORECASE),
     "Destructive recursive delete targeting root/home"),
    (re.compile(r"\bgit\s+push\s+(-[a-zA-Z]*f|--force)", re.IGNORECASE),
     "Force push (rewrites remote history)"),
    (re.compile(r"\bgit\s+reset\s+--hard", re.IGNORECASE),
     "Hard reset (discards uncommitted changes)"),
    (re.compile(r"\bgit\s+clean\s+(-[a-zA-Z]*f|--force)", re.IGNORECASE),
     "Force clean (removes untracked files)"),
    (re.compile(r"\bchmod\s+(-R\s+)?777\s", re.IGNORECASE),
     "Setting world-writable permissions"),
    (re.compile(r"\bcurl\s+.*\|\s*(sudo\s+)?(ba)?sh", re.IGNORECASE),
     "Piping remote script directly to shell execution"),
    (re.compile(r"\bdd\s+.*of=/dev/", re.IGNORECASE),
     "Direct disk write via dd"),
    (re.compile(r"\bmkfs\b", re.IGNORECASE),
     "Filesystem format command"),
    (re.compile(r"\b(DROP|TRUNCATE|DELETE\s+FROM)\s+\S+\s*(;|$)", re.IGNORECASE),
     "Destructive SQL statement"),
    (re.compile(r"\bnpm\s+publish\b", re.IGNORECASE),
     "Publishing package to npm registry"),
    (re.compile(r"\bdocker\s+(rm|rmi)\s+.*(-f|--force)", re.IGNORECASE),
     "Force removing Docker containers/images"),
    (re.compile(r"\bsudo\s+rm\b", re.IGNORECASE),
     "Root-level file deletion"),
]


def detect_danger(tool_name: str, arguments: dict[str, Any]) -> str | None:
    """
    Check if a tool call contains a dangerous pattern.
    
    Returns a human-readable danger description if detected, None if safe.
    Applies only to command-execution tools.
    """
    if tool_name not in ("run_command", "bash", "shell"):
        return None
    
    cmd = arguments.get("CommandLine") or arguments.get("command") or ""
    if not cmd:
        return None
    
    for pattern, desc in _DANGER_PATTERNS:
        if pattern.search(cmd):
            return desc
    
    return None

