"""
Workspace context — Git snapshot and project instruction files (CORTEX.md, etc.).

Aligned with Claude Code-style environment awareness: git status at conversation start
and merged project-level rules that override default assistant behavior.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

# Order: primary project memory, then Claude compatibility, then Cursor rules export.
_PROJECT_INSTRUCTION_FILENAMES = ("CORTEX.md", "CLAUDE.md", "CURSOR_RULES.md")

_GIT_STATUS_MAX_CHARS = 8000

_OVERRIDE_PREFIX = (
    "Codebase and user instructions are shown below. Be sure to adhere to these instructions. "
    "IMPORTANT: These instructions OVERRIDE any default behavior and you MUST follow them exactly as written."
)


def _include_global_sandbox_instructions() -> bool:
    v = os.environ.get("CORTEX_INCLUDE_GLOBAL_SANDBOX_INSTRUCTIONS", "").strip().lower()
    return v in ("1", "true", "yes", "on")


def _git_ok(cwd: str) -> bool:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return r.returncode == 0 and "true" in (r.stdout or "").lower()
    except (OSError, subprocess.TimeoutExpired):
        return False


def _run_git(args: list[str], cwd: str) -> str:
    try:
        r = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if r.returncode != 0:
            return ""
        return (r.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _truncate_block(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 40].rstrip() + "\n\n… (truncated)"


def resolve_git_workspace(workspace_paths: list[str] | None) -> str | None:
    """First configured workspace that is a git work tree, else cwd if it is a repo."""
    if workspace_paths:
        for raw in workspace_paths:
            if not raw:
                continue
            p = os.path.abspath(os.path.expanduser(raw))
            if os.path.isdir(p) and _git_ok(p):
                return p
    cwd = os.path.abspath(os.getcwd())
    if _git_ok(cwd):
        return cwd
    return None


def get_git_snapshot(repo_root: str | None = None) -> str:
    """
    Build a git status snapshot (branch, short status, last 3 commits).

    Returns empty string if not inside a git work tree or git is unavailable.
    """
    cwd = repo_root or os.getcwd()
    if not _git_ok(cwd):
        return ""

    branch = _run_git(["branch", "--show-current"], cwd) or "(detached)"
    status = _run_git(["status", "-s"], cwd)
    status = _truncate_block(status, _GIT_STATUS_MAX_CHARS)
    if not status:
        status = "(clean)"

    log = _run_git(["log", "-n", "3", "--oneline"], cwd)
    if not log:
        log = "(no commits)"

    return (
        "This is the git status at the start of the conversation.\n"
        f"Current branch: {branch}\n"
        "Status:\n"
        f"{status}\n\n"
        "Recent commits:\n"
        f"{log}"
    )


def _workspace_roots(workspace_paths: list[str] | None) -> list[str]:
    if workspace_paths:
        return [p for p in workspace_paths if p]
    return [os.getcwd()]


def collect_project_instructions(
    workspace_paths: list[str] | None,
    *,
    include_global_sandbox: bool | None = None,
) -> str:
    """
    Load and merge CORTEX.md / CLAUDE.md / CURSOR_RULES.md from each workspace root
    and from each workspace's `.cortex/` directory.

    The global sandbox directory (~/.cortex/sandbox/) is excluded by default to
    keep the base system prompt focused on repo-specific instructions. Opt in via
    ``include_global_sandbox=True`` or ``CORTEX_INCLUDE_GLOBAL_SANDBOX_INSTRUCTIONS=1``.
    """
    chunks: list[str] = []
    seen: set[str] = set()
    include_sandbox = (
        _include_global_sandbox_instructions()
        if include_global_sandbox is None
        else include_global_sandbox
    )

    scan_roots = list(_workspace_roots(workspace_paths))
    if include_sandbox:
        sandbox_dir = os.path.expanduser("~/.cortex/sandbox")
        if os.path.isdir(sandbox_dir) and sandbox_dir not in scan_roots:
            scan_roots.append(sandbox_dir)

    for ws in scan_roots:
        try:
            base = Path(ws).expanduser().resolve()
        except OSError:
            continue
        if not base.is_dir():
            continue

        for name in _PROJECT_INSTRUCTION_FILENAMES:
            for candidate in (base / name, base / ".cortex" / name):
                try:
                    key = str(candidate)
                    if key in seen or not candidate.is_file():
                        continue
                    seen.add(key)
                    text = candidate.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    continue
                if not text:
                    continue
                label = f"{name} ({candidate.relative_to(base)})"
                chunks.append(f"### {label}\n\n{text}")

    return "\n\n".join(chunks)


def wrap_project_instructions_block(body: str) -> str:
    """Prefix with the override banner (used by system_prompt assembly)."""
    body = body.strip()
    if not body:
        return ""
    return f"{_OVERRIDE_PREFIX}\n\n{body}"
