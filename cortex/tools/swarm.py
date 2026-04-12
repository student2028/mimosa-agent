"""
Swarm / team tools (Phase 5.3) — coordinator creates parallel teammate sessions.

Inspired by Claude Code's TeamCreate + SendMessage pattern: the orchestrator
spawns one CascadeExecutor per role (each in its own thread). Messages are
queued to a worker; each worker turn runs ``execute()`` to completion and posts
the final text back on a per-role queue for ``await_message``.
"""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass, field
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

logger = logging.getLogger(__name__)

_TEAM_LOCK = threading.Lock()
# conversation_id -> team_name -> TeamRuntime
_TEAMS: dict[str, dict[str, "TeamRuntime"]] = {}

_MAX_ROLES = 8
_SHUTDOWN = object()

# Tools teammates must not receive (avoid nested swarms / coordinator tools).
_WORKER_EXCLUDED_TOOLS: frozenset[str] = frozenset({
    "team_create",
    "send_message",
    "await_message",
    "task_subagent",
    "parallel_subagents",
    "get_subagent_result",
})

_ROLE_HINTS: dict[str, str] = {
    "frontend_dev": "Prioritize UI, components, styling, and client-side behavior.",
    "backend_dev": "Prioritize APIs, services, persistence, and server-side logic.",
    "backend_test": "Prioritize tests, fixtures, and backend verification.",
}


def _conversation_key(ctx: ExecutionContext) -> str:
    return str(ctx.metadata.get("conversation_id") or "").strip()


@dataclass
class TeamRuntime:
    team_name: str
    conversation_id: str
    roles: dict[str, "queue.Queue[str]"]  # per-role reply queues (final text per turn)
    inboxes: dict[str, "queue.Queue[Any]"] = field(default_factory=dict)
    threads: dict[str, threading.Thread] = field(default_factory=dict)
    shutdown: threading.Event = field(default_factory=threading.Event)

    def request_shutdown(self) -> None:
        self.shutdown.set()
        for r, q in self.inboxes.items():
            try:
                q.put_nowait(_SHUTDOWN)
            except Exception:
                pass
        for t in self.threads.values():
            t.join(timeout=5.0)


def _merge_parent_config(parent: ExecutionContext, role: str, team_name: str) -> Any:
    from cortex.config import CascadeConfig

    cfg = CascadeConfig()
    pc = parent.get("config")
    if pc:
        cfg.api_key = pc.api_key
        cfg.api_base = pc.api_base
        cfg.model = pc.model
        cfg.temperature = pc.temperature
        cfg.workspace_paths = list(pc.workspace_paths or [])
        cfg.memory_enabled = pc.memory_enabled
        cfg.memory_file = pc.memory_file
        cfg.core_memory_file = getattr(pc, "core_memory_file", "") or ""
        cfg.max_memories = pc.max_memories
        cfg.feature_flags = dict(pc.feature_flags)
    else:
        import os

        cfg.api_key = os.environ.get("OPENAI_API_KEY", "")
        cfg.api_base = os.environ.get("OPENAI_API_BASE", "")
        cfg.workspace_paths = [os.getcwd()]

    cfg.mode = "code"
    cfg.max_invocations = min(50, getattr(pc, "max_invocations", 50) if pc else 50)
    cfg.total_timeout_seconds = getattr(pc, "total_timeout_seconds", 600) if pc else 600
    cfg.checkpoint_enabled = False
    cfg.swarm_worker_role = role
    cfg.coordinator_mode = False

    hint = _ROLE_HINTS.get(role, f"You are the specialist for role `{role}` in team `{team_name}`.")
    cfg.prompt.system_prompt_override = (
        f"You are a teammate in the `{team_name}` swarm.\n"
        f"{hint}\n\n"
        "You receive instructions from the coordinator via user messages. "
        "Work autonomously using your tools. Reply with a clear, actionable summary of what you did "
        "or what you need next."
    )
    cfg.prompt.system_prompt_override_is_final = True

    from cortex.tools.registry import ToolRegistry
    from cortex.engine import register_default_tools

    reg = ToolRegistry()
    register_default_tools(reg)
    allowed = [n for n in reg.list_tool_names() if n not in _WORKER_EXCLUDED_TOOLS]
    cfg.allowed_tools = set(allowed)

    return cfg


def _worker_thread(
    *,
    role: str,
    team_name: str,
    conversation_id: str,
    inbox: "queue.Queue[Any]",
    out_q: "queue.Queue[str]",
    parent_ctx: ExecutionContext,
    stop: threading.Event,
) -> None:
    from cortex.engine import CascadeExecutor
    from cortex.tools.registry import ToolRegistry
    from cortex.memory.runtime import build_memory_manager

    cfg = _merge_parent_config(parent_ctx, role, team_name)
    registry = ToolRegistry()
    from cortex.engine import register_default_tools

    register_default_tools(registry)
    mm = parent_ctx.get("memory_manager")
    if cfg.memory_enabled and mm is None:
        try:
            mm = build_memory_manager(cfg)
        except Exception as e:
            logger.warning("Swarm worker memory init failed: %s", e)
            mm = None

    executor = CascadeExecutor(config=cfg, tool_registry=registry, memory_manager=mm)

    while not stop.is_set():
        try:
            item = inbox.get(timeout=0.4)
        except queue.Empty:
            continue
        if item is _SHUTDOWN:
            break
        text = str(item).strip()
        if not text:
            continue
        try:
            reply = executor.execute(text)
        except Exception as e:
            logger.exception("Swarm worker %s failed", role)
            reply = f"[{role}] error: {e}"
        try:
            out_q.put(reply, timeout=120)
        except Exception:
            logger.warning("Swarm reply queue blocked for role=%s", role)


class TeamCreateTool(Tool):
    """Create a named team of background Cascade sessions (one thread per role)."""

    def tool_name(self) -> str:
        return "team_create"

    def tool_description(self) -> str:
        return (
            "Create a persistent team of parallel specialist agents. Each role gets its own "
            "Cascade session in a background thread. The orchestrator does not block.\n\n"
            "After creation, use `send_message` to enqueue work for a role, and `await_message` "
            "to collect that role's reply after it finishes one turn.\n\n"
            "Typical roles: `frontend_dev`, `backend_dev`, `backend_test`."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "TeamName": {
                    "type": "string",
                    "description": "Unique name for this team within the conversation.",
                },
                "Roles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Role identifiers (e.g. ['frontend_dev', 'backend_dev']). "
                        f"Max {_MAX_ROLES} roles."
                    ),
                },
            },
            "required": ["TeamName", "Roles"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        if context.metadata.get("swarm_worker_role"):
            return StepResult.error_result(
                "team_create is only available to the coordinator, not teammates",
                StepType.TEAM_CREATE,
            )

        conv = _conversation_key(context)
        if not conv:
            return StepResult.error_result(
                "team_create requires an active cascade conversation_id (run from the main agent)",
                StepType.TEAM_CREATE,
            )

        team_name = (arguments.get("TeamName") or "").strip()
        roles_raw = arguments.get("Roles") or []
        if not team_name:
            return StepResult.error_result("TeamName is required", StepType.TEAM_CREATE)
        if not isinstance(roles_raw, list) or not roles_raw:
            return StepResult.error_result(
                "Roles must be a non-empty array of role names",
                StepType.TEAM_CREATE,
            )

        roles: list[str] = []
        seen: set[str] = set()
        for r in roles_raw:
            s = str(r).strip()
            if not s or s in seen:
                continue
            seen.add(s)
            roles.append(s)

        if not roles:
            return StepResult.error_result("No valid role names after deduplication", StepType.TEAM_CREATE)
        if len(roles) > _MAX_ROLES:
            return StepResult.error_result(
                f"At most {_MAX_ROLES} roles allowed",
                StepType.TEAM_CREATE,
            )

        runtime = TeamRuntime(
            team_name=team_name,
            conversation_id=conv,
            roles={},
            inboxes={},
            threads={},
        )

        with _TEAM_LOCK:
            bucket = _TEAMS.setdefault(conv, {})
            if team_name in bucket:
                return StepResult.error_result(
                    f"Team '{team_name}' already exists for this conversation",
                    StepType.TEAM_CREATE,
                )
            for role in roles:
                runtime.inboxes[role] = queue.Queue()
                runtime.roles[role] = queue.Queue()
                t = threading.Thread(
                    target=_worker_thread,
                    name=f"swarm-{team_name}-{role}",
                    kwargs={
                        "role": role,
                        "team_name": team_name,
                        "conversation_id": conv,
                        "inbox": runtime.inboxes[role],
                        "out_q": runtime.roles[role],
                        "parent_ctx": context,
                        "stop": runtime.shutdown,
                    },
                    daemon=True,
                )
                runtime.threads[role] = t
                t.start()
            bucket[team_name] = runtime

        lines = [
            f"Team `{team_name}` created (conversation `{conv[:12]}…`).",
            f"Roles: {', '.join(roles)}.",
            "",
            "Each role runs in its own background Cascade session.",
            "Use `send_message` with the same TeamName and a Target role to assign work.",
            "Use `await_message` with TeamName and FromRole to collect that role's reply.",
        ]
        return StepResult(
            output="\n".join(lines),
            step_type=StepType.TEAM_CREATE,
            metadata={"team_name": team_name, "roles": roles, "conversation_id": conv},
        )


class SendMessageTool(Tool):
    """Enqueue a user message to a teammate's session (non-blocking)."""

    def tool_name(self) -> str:
        return "send_message"

    def tool_description(self) -> str:
        return (
            "Send a message to a teammate's Cascade session. Does not wait for completion — "
            "the teammate processes it in the background. Use `await_message` to read the reply."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "TeamName": {"type": "string"},
                "Target": {
                    "type": "string",
                    "description": "Role name (must match a role from team_create).",
                },
                "Content": {"type": "string", "description": "Message body (treated as a user turn)."},
            },
            "required": ["TeamName", "Target", "Content"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        if context.metadata.get("swarm_worker_role"):
            return StepResult.error_result(
                "send_message is only available to the coordinator",
                StepType.SEND_MESSAGE,
            )

        conv = _conversation_key(context)
        team_name = (arguments.get("TeamName") or "").strip()
        target = (arguments.get("Target") or "").strip()
        content = (arguments.get("Content") or "").strip()

        if not conv or not team_name or not target:
            return StepResult.error_result(
                "TeamName, Target, and Content are required",
                StepType.SEND_MESSAGE,
            )
        if not content:
            return StepResult.error_result("Content must not be empty", StepType.SEND_MESSAGE)

        with _TEAM_LOCK:
            team = _TEAMS.get(conv, {}).get(team_name)

        if not team:
            return StepResult.error_result(
                f"Unknown team '{team_name}' for this conversation",
                StepType.SEND_MESSAGE,
            )
        inbox = team.inboxes.get(target)
        if not inbox:
            return StepResult.error_result(
                f"Unknown role '{target}' in team '{team_name}'",
                StepType.SEND_MESSAGE,
            )

        try:
            inbox.put_nowait(content)
        except Exception as e:
            return StepResult.error_result(f"Failed to queue message: {e}", StepType.SEND_MESSAGE)

        return StepResult(
            output=(
                f"Queued message to `{target}` on team `{team_name}`. "
                f"Use `await_message` with FromRole=`{target}` to collect the reply."
            ),
            step_type=StepType.SEND_MESSAGE,
            metadata={"team_name": team_name, "target": target},
        )


class AwaitMessageTool(Tool):
    """Block until a teammate's session completes one turn and returns text."""

    def tool_name(self) -> str:
        return "await_message"

    def tool_description(self) -> str:
        return (
            "Wait for a reply from a teammate after you used `send_message`. "
            "Blocks until that role posts a result or the timeout elapses."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "TeamName": {"type": "string"},
                "FromRole": {
                    "type": "string",
                    "description": "Which role to read a reply from (same as send_message Target).",
                },
                "TimeoutSeconds": {
                    "type": "integer",
                    "description": "Max seconds to wait (default 600).",
                },
            },
            "required": ["TeamName", "FromRole"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        if context.metadata.get("swarm_worker_role"):
            return StepResult.error_result(
                "await_message is only available to the coordinator",
                StepType.AWAIT_MESSAGE,
            )

        conv = _conversation_key(context)
        team_name = (arguments.get("TeamName") or "").strip()
        from_role = (arguments.get("FromRole") or "").strip()
        timeout = int(arguments.get("TimeoutSeconds") or 600)
        timeout = max(1, min(timeout, 3600))

        if not conv or not team_name or not from_role:
            return StepResult.error_result(
                "TeamName and FromRole are required",
                StepType.AWAIT_MESSAGE,
            )

        with _TEAM_LOCK:
            team = _TEAMS.get(conv, {}).get(team_name)

        if not team:
            return StepResult.error_result(
                f"Unknown team '{team_name}'",
                StepType.AWAIT_MESSAGE,
            )
        rq = team.roles.get(from_role)
        if not rq:
            return StepResult.error_result(
                f"Unknown role '{from_role}'",
                StepType.AWAIT_MESSAGE,
            )

        try:
            msg = rq.get(timeout=float(timeout))
        except queue.Empty:
            return StepResult(
                output=(
                    f"Timed out after {timeout}s waiting for a reply from `{from_role}` "
                    f"on team `{team_name}`."
                ),
                success=True,
                step_type=StepType.AWAIT_MESSAGE,
                metadata={"timeout": True, "from_role": from_role},
            )

        return StepResult(
            output=f"### Reply from `{from_role}` (team `{team_name}`)\n\n{msg}",
            step_type=StepType.AWAIT_MESSAGE,
            metadata={"from_role": from_role, "team_name": team_name},
        )


def disband_team(conversation_id: str, team_name: str) -> bool:
    """Stop workers for a team (optional cleanup hook)."""
    with _TEAM_LOCK:
        bucket = _TEAMS.get(conversation_id)
        if not bucket:
            return False
        tr = bucket.pop(team_name, None)
    if tr:
        tr.request_shutdown()
        return True
    return False


def reset_teams_for_tests() -> None:
    """Clear registry (tests only)."""
    with _TEAM_LOCK:
        for conv, bucket in list(_TEAMS.items()):
            for _name, tr in list(bucket.items()):
                tr.request_shutdown()
        _TEAMS.clear()
