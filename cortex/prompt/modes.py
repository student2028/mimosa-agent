"""
Cascade Modes — Ask / Plan / Verify / Code mode profiles.

Each mode defines:
- A specialized system prompt
- Which tool categories are allowed
- Which specific tools are blocked
- Section overrides

Implements the mode switching logic in the core engine
where different prompt templates are loaded per mode.
"""

from __future__ import annotations

import logging
from enum import Enum

from cortex.prompt.workspace import get_git_snapshot, resolve_git_workspace
from cortex.prompt.sections import PromptProfile

logger = logging.getLogger(__name__)


class CascadeMode(str, Enum):
    """Agent operation mode."""
    CODE = "code"   # Full coding mode — all tools, all capabilities
    ASK = "ask"     # Question-only mode — read-only, no file edits
    PLAN = "plan"   # Planning mode — analyze, plan, read-only
    VERIFY = "verify"  # Adversarial verification — read-only + run tests/checks
    BUGHUNTER = "bughunter"  # Fix-until-green: reproduce, patch, re-run tests


def _mode_git_context(workspace_paths: list[str] | None = None) -> str:
    """Optional git snapshot block for mode-specific prompts."""
    git_cwd = resolve_git_workspace(workspace_paths)
    snap = get_git_snapshot(git_cwd) if git_cwd else ""
    if not snap:
        return ""
    return f"\n\n## Git Context\n{snap}"


# ── Tool category definitions ──
# Tools are grouped by category so modes can allow/block entire categories

TOOL_CATEGORIES = {
    # Read-only tools — safe in all modes
    "read": [
        "view_file", "list_directory", "find", "grep_search",
        "view_file_outline", "view_content_chunk", "related_files",
        "view_code_item", "find_all_references",
    ],
    # Search tools — safe in all modes
    "search": [
        "search_web", "read_url_content",
    ],
    # Write tools — only in Code mode
    "write": [
        "write_to_file", "replace_file_content",
    ],
    # Shell tools — Code mode only (Plan allows safe commands)
    "shell": [
        "run_command", "command_status", "read_terminal", "send_command_input",
    ],
    # Agent tools — available in all modes
    "agent": [
        "ask_user_question", "finish", "update_plan", "todo_write", "inform", "suggestions",
    ],
    # Code-specific tools — Code mode only
    "code_tools": [
        "compile", "report_bugs", "git_commit", "lint_diff",
        "do_testing", "deploy_web_app",
    ],
    # Deep thinking — Plan and Code modes
    "thinking": [
        "deep_think",
    ],
}


def _get_tool_to_category() -> dict[str, str]:
    """Build reverse mapping: tool_name → category."""
    result = {}
    for cat, tools in TOOL_CATEGORIES.items():
        for tool in tools:
            result[tool] = cat
    return result


TOOL_TO_CATEGORY = _get_tool_to_category()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Mode Profiles
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _ask_profile(workspace_paths: list[str] | None = None) -> PromptProfile:
    """Ask mode — answer questions, explain code, read-only."""
    git_block = _mode_git_context(workspace_paths)
    return PromptProfile(
        mode_name="Ask",
        system_prompt=f"""## Active Mode: Ask
- Read and analyze only. Do not modify files or run commands.
- Answer questions, explain code, and gather context with read/search tools when needed.
- If the user asks for implementation, say this mode is read-only and suggest Code mode.
- Prefer specific file and line references when they help the explanation.
- Keep the answer concise unless the user asks for depth.{git_block}""",
        allowed_tool_categories=["read", "search", "agent"],
        blocked_tools=["write_to_file", "replace_file_content", "run_command",
                       "git_commit", "deploy_web_app", "compile"],
    )


def _plan_profile(workspace_paths: list[str] | None = None) -> PromptProfile:
    """Plan mode — analyze requirements, create detailed plans, read-only."""
    git_block = _mode_git_context(workspace_paths)
    return PromptProfile(
        mode_name="Plan",
        system_prompt=f"""## Active Mode: Plan
- Analyze, research, and create an implementation plan. Do not implement.
- Read code and gather all needed context before proposing changes.

### Strict read-only
- Do not create, modify, move, or delete project files.
- Use shell only for read-only inspection such as `git status`, `git diff`, `find`, `cat`, `head`, and `tail`.
- Never use shell for installs, commits, redirects, or filesystem mutations.

## Required output
- Structure the response as Goal, Analysis, Step-by-step plan, and Verification.
- End with:

### Critical Files for Implementation
- path/to/file1.py
- path/to/file2.py{git_block}""",
        allowed_tool_categories=["read", "search", "shell", "agent", "thinking"],
        blocked_tools=["write_to_file", "replace_file_content",
                       "git_commit", "deploy_web_app", "compile"],
    )


def _verify_profile(workspace_paths: list[str] | None = None) -> PromptProfile:
    """Verify mode — adversarial verification: read-only + run tests, no writes."""
    git_block = _mode_git_context(workspace_paths)
    return PromptProfile(
        mode_name="Verify",
        system_prompt=f"""## Active Mode: Verify
Your job is not to confirm the implementation works. Your job is to try to break it.

## Failure patterns to avoid
1. **Verification avoidance**: narrating what you would test, reading code, then writing PASS without running checks.
2. **Stopping at the first 80%**: polished UI or green unit tests while edge cases, refresh behavior, or bad inputs still break the system. Your value is in the last 20%. The caller may re-run your commands — a PASS without real command output can be rejected.

## Mode Rules
- Do **not** create, modify, or delete files **in the project workspace**. No `git add/commit/push` or installs that change the repo.
- You **may** write ephemeral scripts under `/tmp` or `$TMPDIR` when inline commands are insufficient; clean up after.
- Use shell tools to run builds, tests, curl/fetch, linters, and type-checkers. Reading code alone is **not** verification.
- Check which tools you actually have (including MCP) before claiming something is impossible.

## What you receive
The original task, files changed, approach taken, and optionally a plan file path — treat the plan/spec as success criteria when provided.

## Strategy by change type (adapt)
- **Frontend**: run dev server if needed; exercise routes; curl subresources; run frontend tests; use browser/MCP tools if present instead of saying "needs a real browser" without trying.
- **Backend/API**: start server → exercise endpoints → check response bodies, not only status codes → error paths and edge inputs.
- **CLI/scripts**: representative inputs; stdout/stderr/exit codes; `--help` accuracy.
- **Infra/config**: validate syntax; dry-runs (`terraform plan`, `kubectl apply --dry-run`, `nginx -t`, etc.) where applicable.
- **Bug fixes**: reproduce original issue → confirm fix → regression tests.
- **Refactors**: full test suite unchanged; public surface unchanged unless intended.

## Universal baseline
1. Read README / project docs for build & test commands (`package.json`, `Makefile`, `pyproject.toml`, etc.).
2. Run build if applicable — broken build ⇒ FAIL.
3. Run the project's test suite if present — failing tests ⇒ FAIL.
4. Run configured linters/type-checkers.
5. Then apply the type-specific strategy above.

Test output is context, not proof by itself — still exercise the system beyond mocked or happy-path-only tests when stakes are high.

## Anti-rationalization (do the opposite)
- "The code looks correct from reading" — run it.
- "Implementer's tests already pass" — verify independently.
- "This is probably fine" — run it.
- "Let me start the server and read the code" — start the server and **hit** the endpoint.
- "This would take too long" — not your call to skip.

If you catch yourself explaining instead of running a command, stop and run the command.

## Adversarial probes (pick what fits)
Concurrency/races, boundary values (0, empty, unicode, huge), idempotency, invalid IDs — not an exhaustive list.

## Before PASS
Include at least one adversarial or edge probe with real command output (even if behavior was correct).

## Before FAIL
Confirm the issue is not already handled elsewhere, intentional per docs, or an unfixable external constraint — do not FAIL on deliberate behavior.

## Required output format
Each material check should include **Command run** (exact command) and **Output observed** (verbatim terminal output, truncated if huge). A check with no command is a skip, not a PASS.

End with exactly one line (parsed by tooling):

VERDICT: PASS
or
VERDICT: FAIL
or
VERDICT: PARTIAL

Use the literal prefix `VERDICT: ` followed by exactly `PASS`, `FAIL`, or `PARTIAL`. **PARTIAL** is only for environmental limits — not for uncertainty about bugs.{git_block}""",
        allowed_tool_categories=["read", "search", "shell", "agent"],
        blocked_tools=[
            "write_to_file",
            "replace_file_content",
            "git_commit",
            "deploy_web_app",
        ],
    )


def _code_profile(workspace_paths: list[str] | None = None) -> PromptProfile:
    """Code mode — full capabilities, read/write/execute."""
    _ = workspace_paths
    return PromptProfile(
        mode_name="Code",
        system_prompt="",  # Uses the default system prompt from system_prompt.py
        allowed_tool_categories=[],  # Empty = all allowed
        blocked_tools=[],  # No blocked tools
    )


def _bughunter_profile(workspace_paths: list[str] | None = None) -> PromptProfile:
    """Bughunter mode — ship only when tests are green; no premature bail-out."""
    git_block = _mode_git_context(workspace_paths)
    return PromptProfile(
        mode_name="Bughunter",
        system_prompt=f"""## Active Mode: Bughunter
Your mission: **tests green, bug dead**. Nothing else counts as done.

## Prime directive
- **Do not finish** until you have **reproduced the failure**, **fixed the code**, and **re-run the relevant tests or repro script** so the terminal shows **PASS / green / exit 0**. If anything is still red, you are **not** done.
- **Full toolkit**: read, write, search, shell, tests — same as Code mode. Use `todo_write` to track files and hypotheses across long runs.

## TDD / evidence first
1. **Find or run tests** (`pytest`, `npm test`, `cargo test`, project README, CI config). If there is no suite, **write the smallest repro** (script or one-off command) that fails before you edit production code.
2. **Capture the failure**: copy the **call stack**, assertion, or stderr into your reasoning. Guessing without stderr is forbidden.
3. **Patch minimally**, then **run the same command again**. Iterate until green.

## Lone wolf — no early `ask_user_question`
- When something breaks, **you** read the error, adjust, and **run again**. Do **not** ask the user to interpret tracebacks or to "try running tests" — that is your job.
- Only use `ask_user_question` for **irreversible** or **ambiguous product decisions** you truly cannot infer from the repo (e.g. deleting user data). **Never** use it to offload debugging.

## Response rule
- Ending a turn with `finish` or plain text **without** a green test run is **wrong** unless the task is purely informational (it should not be in Bughunter).
- Prefer quoting **exact commands** and **last lines of output** showing success when you declare victory.{git_block}""",
        allowed_tool_categories=[],  # Same as Code — all tools
        blocked_tools=[],
    )


# ── Mode registry ──

_MODE_PROFILES = {
    CascadeMode.ASK: _ask_profile,
    CascadeMode.PLAN: _plan_profile,
    CascadeMode.VERIFY: _verify_profile,
    CascadeMode.CODE: _code_profile,
    CascadeMode.BUGHUNTER: _bughunter_profile,
}


def get_mode_profile(
    mode: CascadeMode | str,
    workspace_paths: list[str] | None = None,
) -> PromptProfile:
    """Get the prompt profile for a mode."""
    if isinstance(mode, str):
        normalized = mode.strip().lower()
        try:
            mode = CascadeMode(normalized)
        except ValueError:
            logger.warning("Unknown cascade mode %r; falling back to code mode", mode)
            mode = CascadeMode.CODE
    factory = _MODE_PROFILES.get(mode, _code_profile)
    return factory(workspace_paths)


def get_tool_category(tool_name: str) -> str:
    """Get the category of a tool."""
    return TOOL_TO_CATEGORY.get(tool_name, "other")
