#!/usr/bin/env python3
"""
Mimosa — FastAPI backend server.

Bridges the Mimosa WebUI/App frontend with the CascadeExecutor engine.
Provides REST + SSE streaming endpoints matching the frontend's API contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import html as _html
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlparse, unquote

import httpx

from fastapi import FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles

from dotenv import load_dotenv

from cortex import __version__ as _MIMOSA_VERSION
from cortex.config import CascadeConfig
from cortex.constants import SSEEvent, BuiltinTool
from cortex.engine import CascadeExecutor, register_default_tools, register_mcp_tools
from cortex.llm.client import LLMClient
from cortex.mcp_manager import MCPManager
from cortex.memory.runtime import build_memory_manager
from cortex.arena import (
    Arena,
    ArenaMode,
    ArenaOrchestrator,
    ArenaTaskState,
    ArtifactKind,
    DiscussionStatus,
    OrchestrationPolicy,
    ParticipantKind,
    WorkItem,
    WorkItemStatus,
    get_arena_manager,
)
from cortex.session import get_session_manager, CascadeRunState
from cortex.scheduler.proactive import (
    build_schedule_execution_prompt,
    ensure_nightly_planner_schedule,
    run_proactive_planner,
)
from cortex.tools.registry import ToolRegistry
from cortex.trajectory import CortexTrajectoryStep

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Config — loaded from .env
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

BASE_DIR = Path(__file__).parent
CORTEX_DIR = BASE_DIR / ".cortex"
SKILLS_DIR = CORTEX_DIR / "skills"
CONFIG_FILE = CORTEX_DIR / "config.json"
AGENT_PROFILES_FILE = CORTEX_DIR / "agent_profiles.json"
ARENAS_DIR = CORTEX_DIR / "rooms"
TASKS_DIR = CORTEX_DIR / "tasks"
FEISHU_DIR = BASE_DIR / "feishu"
FEISHU_DATA_DIR = FEISHU_DIR / "data"
FEISHU_CHATS_FILE = FEISHU_DATA_DIR / "feishu_chats.json"
FEISHU_NOTIFY_QUEUE_FILE = FEISHU_DATA_DIR / "notify_queue.json"
WECHAT_DIR = BASE_DIR / "wechat"
WECHAT_DATA_DIR = WECHAT_DIR / "data"
WECHAT_NOTIFY_QUEUE_FILE = WECHAT_DATA_DIR / "notify_queue.json"
AUTH_TOKEN_FILE = CORTEX_DIR / "auth_token"

# Load .env file
load_dotenv(BASE_DIR / ".env")


# ── Auth token management (extracted to cortex.auth) ──
from cortex.auth import load_or_create_auth_token, BearerTokenMiddleware

AUTH_TOKEN: str = load_or_create_auth_token(CORTEX_DIR)

# ── Provider discovery (extracted to cortex.providers) ──
from cortex.providers import init_providers, resolve_model_selection as _resolve_model_impl

(
    _provider_cfgs,
    _provider_cfg_map,
    _active_provider_cfg,
    MODEL_OPTIONS,
    DEFAULT_API_BASE,
    DEFAULT_API_KEY,
) = init_providers()


def _resolve_model_selection(model_id: str | None) -> dict[str, Any]:
    return _resolve_model_impl(
        model_id,
        provider_cfg_map=_provider_cfg_map,
        provider_cfgs=_provider_cfgs,
        active_provider_cfg=_active_provider_cfg,
        model_options=MODEL_OPTIONS,
    )

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Global state helpers
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

_global_rules: str = ""


def _load_global_config() -> dict:
    global _global_rules
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text("utf-8"))
            _global_rules = data.get("rules", "")
            return data
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    return {"rules": ""}


def _save_global_config(data: dict) -> None:
    global _global_rules
    CORTEX_DIR.mkdir(parents=True, exist_ok=True)
    _global_rules = data.get("rules", "")
    CONFIG_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _normalize_agent_profile(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    agent_id = str(item.get("agent_id") or item.get("id") or "").strip() or uuid.uuid4().hex[:16]
    name = str(item.get("name") or "").strip()
    if not name:
        return None
    model = str(item.get("model") or "").strip()
    role_prompt = str(item.get("role_prompt") or "").strip()
    avatar = str(item.get("avatar") or "").strip()
    raw_tags = item.get("tags")
    tags = [str(tag).strip() for tag in raw_tags if str(tag).strip()] if isinstance(raw_tags, list) else []
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    raw_allowed_tools = item.get("allowed_tools")
    allowed_tools = [str(t).strip() for t in raw_allowed_tools if str(t).strip()] if isinstance(raw_allowed_tools, list) else []
    raw_skills = item.get("skills")
    skills = [str(s).strip() for s in raw_skills if str(s).strip()] if isinstance(raw_skills, list) else []
    created_at = item.get("created_at")
    updated_at = item.get("updated_at")
    now = time.time()
    return {
        "agent_id": agent_id,
        "name": name,
        "model": model,
        "role_prompt": role_prompt,
        "avatar": avatar,
        "tags": tags,
        "allowed_tools": allowed_tools,
        "skills": skills,
        "metadata": dict(metadata),
        "created_at": float(created_at) if isinstance(created_at, (int, float)) else now,
        "updated_at": float(updated_at) if isinstance(updated_at, (int, float)) else now,
    }


def _load_agent_profiles() -> list[dict[str, Any]]:
    if not AGENT_PROFILES_FILE.exists():
        return []
    try:
        raw = json.loads(AGENT_PROFILES_FILE.read_text("utf-8"))
    except (Exception, BaseException) as e:
        if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
        logger.warning("Failed to read agent profiles: %s", e)
        return []
    if not isinstance(raw, list):
        return []
    profiles: list[dict[str, Any]] = []
    for item in raw:
        normalized = _normalize_agent_profile(item)
        if normalized:
            profiles.append(normalized)
    return profiles


def _save_agent_profiles(profiles: list[dict[str, Any]]) -> None:
    CORTEX_DIR.mkdir(parents=True, exist_ok=True)
    AGENT_PROFILES_FILE.write_text(
        json.dumps(profiles, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _get_agent_profile(agent_id: str) -> dict[str, Any] | None:
    for profile in _load_agent_profiles():
        if profile["agent_id"] == agent_id:
            return profile
    return None


def _get_agent_profile_safe(agent_id: str) -> dict[str, Any] | None:
    agent_id = str(agent_id or "").strip()
    if not agent_id:
        return None
    try:
        return _get_agent_profile(agent_id)
    except (OSError, json.JSONDecodeError, KeyError, ValueError) as e:
        logger.warning("Failed to load profile %r while resolving model: %s", agent_id, e)
        return None


def _is_known_model_selection(model_id: str) -> bool:
    selected = str(model_id or "").strip()
    if not selected:
        return False
    for item in MODEL_OPTIONS:
        if selected == str(item.get("id") or "").strip():
            return True
        if selected == str(item.get("raw_model") or "").strip():
            return True
    return False


def _resolve_runner_model(
    requested_model: Any,
    *,
    agent_id: str = "",
    bound_profile: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """
    Resolve the effective runner model for request-bound agent execution.

    Priority:
    1. Request model
    2. Valid agent profile model
    3. Server default model
    """
    requested = str(requested_model or "").strip()
    profile = bound_profile if bound_profile is not None else _get_agent_profile_safe(agent_id)
    profile_model = str((profile or {}).get("model") or "").strip()

    if requested:
        return requested, profile

    if profile_model:
        if _is_known_model_selection(profile_model):
            return profile_model, profile
        logger.warning(
            "Profile %r requested unknown/unavailable model %r; falling back to request/default model",
            agent_id,
            profile_model,
        )

    return (MODEL_OPTIONS[0]["id"] if MODEL_OPTIONS else ""), profile


def _agent_profile_summary(profile: dict[str, Any]) -> dict[str, Any]:
    return {
        "agent_id": profile["agent_id"],
        "name": profile["name"],
        "model": profile["model"],
        "role_prompt": profile["role_prompt"],
        "avatar": profile.get("avatar", ""),
        "tags": list(profile.get("tags") or []),
        "allowed_tools": list(profile.get("allowed_tools") or []),
        "skills": list(profile.get("skills") or []),
        "metadata": dict(profile.get("metadata") or {}),
        "created_at": profile["created_at"],
        "updated_at": profile["updated_at"],
    }


# Load on startup
_load_global_config()

# ── MCP Manager ──
_mcp_manager = MCPManager(config_dir=str(CORTEX_DIR))
_mcp_manager.load_config()
_server_start_time = time.time()

# ── Unified SQLite Persistence ──
from cortex.db import CortexDB, get_db as _get_cortex_db
_cortex_db = CortexDB(str(CORTEX_DIR / "cortex.db"))

# ── Notification Manager ──
from cortex.notify import (
    DesktopChannel,
    FeishuChannel,
    Notification,
    NotificationManager,
    WeChatChannel,
    WebhookChannel,
)

_notification_manager = NotificationManager(db=_cortex_db)
_notification_manager.register(DesktopChannel())
_notification_manager.register(FeishuChannel(queue_file=FEISHU_NOTIFY_QUEUE_FILE))
_notification_manager.register(WeChatChannel(queue_file=WECHAT_NOTIFY_QUEUE_FILE))
# Webhook channel is configured dynamically via /v1/notify/config
_webhook_url = os.environ.get("NOTIFY_WEBHOOK_URL", "")
if not _webhook_url:
    # Try restoring from persisted config
    try:
        if CONFIG_FILE.exists():
            _saved_cfg = json.loads(CONFIG_FILE.read_text("utf-8"))
            _webhook_url = _saved_cfg.get("notifications", {}).get("webhook_url", "")
            _webhook_headers = _saved_cfg.get("notifications", {}).get("webhook_headers", {})
            if _webhook_url:
                _notification_manager.register(WebhookChannel(url=_webhook_url, headers=_webhook_headers))
                logger.info("Restored webhook notification channel from config.json")
    except (OSError, json.JSONDecodeError, KeyError):
        pass
if not _webhook_url:
    _notification_manager.register(WebhookChannel())  # disabled by default
elif os.environ.get("NOTIFY_WEBHOOK_URL"):
    _notification_manager.register(WebhookChannel(url=_webhook_url))

WEBHOOK_HISTORY_FILE = CORTEX_DIR / "webhook_history.json"
_webhook_history_lock = threading.Lock()
_webhook_semaphore = asyncio.Semaphore(3)  # max 3 concurrent webhook agents

_VALID_CASCADE_MODES = frozenset({"ask", "plan", "verify", "code", "bughunter"})


def _normalize_chat_mode(raw: Any) -> str:
    """Map client `mode` to engine mode; unknown values fall back to code."""
    if raw is None:
        return "code"
    s = str(raw).strip().lower()
    return s if s in _VALID_CASCADE_MODES else "code"


def _trust_forwarded_origin() -> bool:
    v = (os.environ.get("CORTEX_TRUST_X_FORWARDED_ORIGIN") or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def _normalize_public_base_url(raw: str) -> str:
    """
    Normalize an origin to ``scheme://host[:port]``.

    Rejects unsafe or malformed values such as paths, queries, fragments,
    userinfo, or unsupported schemes. Returns ``""`` when invalid.
    """
    text = (raw or "").strip()
    if not text or any(ch in text for ch in ("\r", "\n", "\t", " ", "<", ">", "`", '"', "'")):
        return ""

    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""

    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        return ""
    if parsed.username or parsed.password:
        return ""
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return ""

    hostname = parsed.hostname
    if not hostname:
        return ""

    port = parsed.port
    if ":" in hostname and not hostname.startswith("["):
        host = f"[{hostname}]"
    else:
        host = hostname
    if port is not None:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def _infer_public_base_url(request: Request) -> str:
    """
    HTTP origin the client used to reach this API — typically the same string as the
    mobile app's configured backend URL.

    ``X-Forwarded-*`` is only trusted when ``CORTEX_TRUST_X_FORWARDED_ORIGIN=1``.
    This avoids letting arbitrary clients inject request-derived text into the
    system prompt through spoofed proxy headers.
    """
    if _trust_forwarded_origin():
        forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
        forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
        if forwarded_host:
            forwarded = _normalize_public_base_url(f"{forwarded_proto or request.url.scheme}://{forwarded_host}")
            if forwarded:
                return forwarded

    base = _normalize_public_base_url(str(request.base_url).rstrip("/"))
    return base


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Streaming Agent Runner (reuses SessionManager)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class StreamingAgentRunner:
    """Runs a CascadeExecutor natively in the event loop and streams SSE events."""

    def __init__(
        self,
        model: str,
        cascade_id: str = "",
        system_prompt_append: str = "",
        event_listener: Callable[[str, Any], None] | None = None,
        storage_scope: dict[str, str] | None = None,
        allowed_tools: list[str] | None = None,
        skills: list[str] | None = None,
        agent_id: str = "",
        history_messages: list[dict] | None = None,
        is_background: bool = False,
        mode: str = "code",
        public_base_url: str = "",
        workdir: str = "",
    ):
        self.model = model
        self.mode = _normalize_chat_mode(mode)
        self.cascade_id = cascade_id
        self.system_prompt_append = system_prompt_append.strip()
        self.public_base_url = public_base_url.strip()
        self.workdir = workdir.strip()
        self.event_listener = event_listener
        self.storage_scope = dict(storage_scope or {})
        self.allowed_tools = list(allowed_tools or [])
        self.skills = list(skills or [])
        self.agent_id = agent_id
        self.history_messages = history_messages or []  # frontend chat history for session recovery
        self.is_background = is_background
        self._queue: asyncio.Queue = asyncio.Queue()
        self._done = False
        self._session = None
        self._task: asyncio.Task | None = None
        self._images: list[dict] | None = None  # multimodal images for current turn
        self._has_user_visible_output = False

    def _emit(self, etype: str, edata) -> None:
        """Push event to async queue (thread-safe) and session buffer."""
        if etype in ("content", "replace_content", SSEEvent.ERROR, SSEEvent.FINAL):
            self._has_user_visible_output = True
        elif (
            etype == SSEEvent.TOOL_CALL
            and isinstance(edata, dict)
            and bool(edata.get("awaitingAnswer"))
        ):
            self._has_user_visible_output = True
        try:
            loop = asyncio.get_running_loop()
            loop.call_soon_threadsafe(self._queue.put_nowait, (etype, edata))
        except RuntimeError:
            self._queue.put_nowait((etype, edata))
        if self._session:
            self._session.push_event(etype, edata)
        if self.event_listener:
            try:
                self.event_listener(etype, edata)
            except (Exception, BaseException) as e:
                if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                    raise
                logger.warning("StreamingAgentRunner event listener failed: %s", e)

    async def run_and_stream(self, msg: str, images: list[dict] | None = None):
        """Start the async engine task and yield SSE events."""
        self._images = images
        self._done = False
        self._has_user_visible_output = False
        self._task = asyncio.create_task(self._run(msg))

        try:
            while True:
                try:
                    etype, edata = await asyncio.wait_for(
                        self._queue.get(), timeout=0.3
                    )
                except asyncio.TimeoutError:
                    if self._done:
                        while not self._queue.empty():
                            etype, edata = self._queue.get_nowait()
                            formatted = _format_sse_event(self.cascade_id, etype, edata)
                            if formatted:
                                yield formatted
                            if etype == "done":
                                break
                        break
                    yield ": keepalive\n\n"
                    continue

                formatted = _format_sse_event(self.cascade_id, etype, edata)
                if formatted:
                    yield formatted
                if etype == "done":
                    break

            yield "data: [DONE]\n\n"
        except asyncio.CancelledError:
            # Client disconnected (e.g. mobile app went to background).
            # Do NOT cancel the executor — let the agent keep running.
            # Events continue flowing to session._event_buffer so the
            # client can reconnect via GET /v1/cascade/{id}/resume.
            task_status = "running" if (self._task and not self._task.done()) else "done/none"
            logger.warning(
                "SSE client disconnected for cascade %s — agent task %s, done=%s",
                self.cascade_id[:8], task_status, self._done,
            )
        finally:
            if self._task:
                if self._done or self._task.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await self._task

    async def run_headless(self, msg: str, images: list[dict] | None = None) -> None:
        """Run the agent without SSE streaming semantics.

        Scheduled/background tasks should use this path so transport-level
        disconnect handling in ``run_and_stream`` does not interfere with
        completion/cancellation semantics.
        """
        self._images = images
        self._done = False
        self._has_user_visible_output = False
        self._task = asyncio.create_task(self._run(msg))
        try:
            await self._task
        finally:
            while not self._queue.empty():
                with contextlib.suppress(asyncio.QueueEmpty):
                    self._queue.get_nowait()

    def _configure_executor_callbacks(self, executor: CascadeExecutor) -> None:
        """Bind runner callbacks to an executor instance."""
        executor._on_step_start = self._on_start
        executor._on_step_complete = self._on_done
        executor._on_llm_response = self._on_llm
        executor._on_llm_chunk = self._on_llm_chunk

    def _apply_request_prompt_context(self, config: CascadeConfig) -> None:
        """Apply global and request-scoped system prompt append sections."""
        prompt_parts: list[str] = []
        if _global_rules:
            prompt_parts.append(f"<user_rules>\n{_global_rules}\n</user_rules>")
        if self.system_prompt_append:
            prompt_parts.append(self.system_prompt_append)
        config.prompt.system_prompt_append = "\n\n".join(prompt_parts) if prompt_parts else None

    def _apply_profile_config(self, config, session) -> None:
        """Apply per-agent tool whitelist and skill paths to executor config.

        Called on EVERY turn (both new and reused executor paths) so that
        profile constraints are always in effect, regardless of executor reuse.

        Priority: runner params (explicit) > session-bound profile > no limits.
        Profile is cached on this runner instance to avoid repeated file I/O
        within the same turn.
        """
        effective_allowed_tools = self.allowed_tools
        effective_skills = self.skills
        prompt_cfg = getattr(config, "prompt", None)
        if prompt_cfg is not None:
            prompt_cfg.persona_prompt = None

        # When an agent profile is bound, ALWAYS use its tool/skill config
        # (the frontend sends global skills in every request, which previously
        # prevented this branch from ever executing)
        if session.agent_id:
            cached_agent_id = getattr(self, "_cached_profile_agent_id", None)
            if cached_agent_id != session.agent_id:
                try:
                    self._cached_profile = _get_agent_profile(session.agent_id)
                    self._cached_profile_agent_id = session.agent_id
                except (OSError, json.JSONDecodeError, KeyError) as e:
                    logger.warning(
                        "Session %s: failed to load profile '%s': %s — "
                        "falling back to unrestricted tool access",
                        session.cascade_id[:8], session.agent_id, e,
                    )
                    self._cached_profile = None
                    self._cached_profile_agent_id = session.agent_id
            bound_profile = self._cached_profile
            if bound_profile:
                profile_tools = bound_profile.get("allowed_tools") or []
                profile_skills = bound_profile.get("skills") or []
                role_prompt = str(bound_profile.get("role_prompt") or "").strip()

                # Apply profile persona as a dedicated prompt layer so it works
                # in every mode without overwriting the kernel system prompt.
                if role_prompt and prompt_cfg is not None:
                    prompt_cfg.persona_prompt = role_prompt

                # Profile takes precedence; runner params are fallback
                if profile_tools:
                    effective_allowed_tools = profile_tools
                if profile_skills:
                    effective_skills = profile_skills
                logger.info(
                    "Session %s: profile '%s' → %d tools, %d skills, %s",
                    session.cascade_id[:8],
                    bound_profile.get("name", session.agent_id),
                    len(effective_allowed_tools),
                    len(effective_skills),
                    "w/ role_prompt" if role_prompt else "no role_prompt"
                )
            else:
                logger.warning(
                    "Session %s: bound profile '%s' not found — "
                    "falling back to unrestricted tool access",
                    session.cascade_id[:8],
                    session.agent_id,
                )
        # Fetch active MCP tools and auto-whitelist them
        # (Since profile tools are a strict whitelist, dynamically connected MCP 
        # servers' tools would otherwise be blocked because their names aren't 
        # in the static JSON profile).
        mcp_tool_names = []
        if _mcp_manager:
            mcp_tool_names = [t.name for t in _mcp_manager.get_all_tools()]

        # Reset first so stale values from previous turns don't linger
        config.allowed_tools = set(effective_allowed_tools) if effective_allowed_tools else set()
        if effective_allowed_tools and mcp_tool_names:
            config.allowed_tools.update(mcp_tool_names)
        
        config.skills_paths = list(effective_skills) if effective_skills else []
        # Diagnostic: log final allowed_tools state
        has_search = "search_web" in config.allowed_tools
        logger.info(
            "Session %s: _apply_profile_config → agent_id=%r, "
            "allowed_tools=%d items, search_web_allowed=%s",
            session.cascade_id[:8], session.agent_id,
            len(config.allowed_tools), has_search,
        )

    @staticmethod
    def _seed_trajectory_from_history(
        trajectory: CortexTrajectory, history: list[dict]
    ) -> None:
        """Seed a fresh trajectory with prior conversation turns from the frontend.

        When the server restarts and the in-memory session is lost, the frontend
        still has the chat history. This method reconstructs lightweight trajectory
        steps from those messages so the LLM sees conversation continuity.

        Only user/assistant TEXT messages are injected (no tool calls — those are
        lost and cannot be reconstructed). This is "good enough" for context: the
        model knows what was discussed even if it doesn't have detailed tool outputs.
        """
        from cortex.tools.base import StepType, StepSource, StepStatus
        from cortex.llm.message import ChatMessage

        seeded = 0
        for msg in history:
            role = msg.get("role")
            content = msg.get("content", "")
            if not content:
                continue

            if role == "user":
                step = trajectory.create_step(
                    step_type=StepType.USER_INPUT,
                    source=StepSource.USER_EXPLICIT,
                )
                step.output = content
                step.mark_done(content)
                seeded += 1
            elif role == "assistant":
                step = trajectory.create_step(
                    step_type=StepType.INFORM,
                    source=StepSource.MODEL,
                )
                step.assistant_message = ChatMessage.assistant(content)
                step.mark_done(content)
                seeded += 1

        if seeded:
            logger.info(
                "Session recovery: seeded trajectory %s with %d historical messages",
                trajectory.id, seeded,
            )

    def _build_executor(self, session) -> CascadeExecutor:
        """Create a fresh executor for a session."""
        config = CascadeConfig()
        import os
        if os.environ.get("LLM_MAX_INVOCATIONS"):
            config.max_invocations = int(os.environ["LLM_MAX_INVOCATIONS"])
        model_cfg = _resolve_model_selection(self.model)
        config.api_key = model_cfg["api_key"] or DEFAULT_API_KEY
        config.api_base = model_cfg["api_base"] or DEFAULT_API_BASE
        config.model = model_cfg["raw_model"]
        config.mode = self.mode
        _default_workspace = Path.home() / "code"
        _default_workspace.mkdir(parents=True, exist_ok=True)
        config.workspace_paths = [str(_default_workspace)]
        config.checkpoint_enabled = True
        config.checkpoint_dir = self.storage_scope.get(
            "checkpoint_dir",
            str(CORTEX_DIR / "checkpoints"),
        )
        config.temperature = 0.0
        config.utility_model = os.environ.get("UTILITY_MODEL", "")
        # 支持 UTILITY_PROVIDER 指向不同的 provider
        utility_provider = os.environ.get("UTILITY_PROVIDER", "").strip().lower()
        if utility_provider:
            u_cfg = _provider_cfg_map.get(utility_provider, {})
            config.utility_api_base = u_cfg.get("api_base", "")
            config.utility_api_key = u_cfg.get("api_key", "")
        config.session_id = session.cascade_id
        config.public_base_url = self.public_base_url
        if self.workdir:
            config.workdir = self.workdir
        self._apply_request_prompt_context(config)
        self._apply_profile_config(config, session)

        config.memory_file = self.storage_scope.get(
            "memory_dir",
            str(CORTEX_DIR / "memories"),
        )
        config.core_memory_file = self.storage_scope.get(
            "core_memory_file",
            str(CORTEX_DIR / "core_memory.json"),
        )
        mem_manager = build_memory_manager(config)

        reg = ToolRegistry()
        register_default_tools(reg)
        register_mcp_tools(reg, _mcp_manager)
        executor = CascadeExecutor(
            config=config,
            tool_registry=reg,
            memory_manager=mem_manager,
            on_step_start=self._on_start,
            on_step_complete=self._on_done,
            on_llm_response=self._on_llm,
            on_llm_chunk=self._on_llm_chunk,
        )
        if hasattr(session, "trajectory") and session.trajectory is not None:
            executor._trajectory = session.trajectory
            logger.info(
                "Injected restored trajectory (%s steps) into new executor for session %s",
                len(session.trajectory),
                session.cascade_id[:8],
            )
        session.executor = executor
        session.config = config
        # Inject notification manager for NotifyUserTool
        executor._execution_context.metadata["notification_manager"] = _notification_manager
        executor._execution_context.metadata["cascade_session"] = session
        # Tools can push live SSE via the same path as LLM chunks.
        executor._execution_context.metadata["sse_emit"] = self._emit
        return executor

    async def _wait_for_executor_idle(
        self,
        executor: CascadeExecutor | Any | None,
        *,
        timeout_s: float = 4.0,
    ) -> bool:
        """Wait for a reused executor to fully leave its previous turn."""
        from cortex.config import CascadeRunStatus

        if executor is None:
            return True

        waited = 0.0
        while (
            getattr(executor, "status", CascadeRunStatus.IDLE)
            != CascadeRunStatus.IDLE
            and waited < timeout_s
        ):
            await asyncio.sleep(0.1)
            waited += 0.1

        return getattr(executor, "status", CascadeRunStatus.IDLE) == CascadeRunStatus.IDLE

    async def _wait_for_turn_shutdown(
        self,
        session,
        executor: CascadeExecutor | Any | None,
        *,
        runner_task: asyncio.Task | Any | None = None,
        timeout_s: float = 4.0,
    ) -> bool:
        """Wait until the previous turn's executor is idle.

        Only checks ``executor.status == IDLE`` — this is set as the very
        first line of ``execute_async``'s finally block, so it triggers
        almost immediately once the engine loop exits.  We intentionally
        do NOT wait for ``runner_task.done()`` because the runner's
        finally block (checkpoint / memory save) can take seconds and
        would cause the "task still canceling" timeout.  The old runner
        is guarded in ``_run()`` to skip ``finish_session()`` when it
        has been superseded, so concurrent tail cleanup is safe.
        """
        from cortex.config import CascadeRunStatus

        waited = 0.0
        while waited < timeout_s:
            executor_idle = (
                executor is None
                or getattr(executor, "status", CascadeRunStatus.IDLE)
                == CascadeRunStatus.IDLE
            )
            if executor_idle:
                return True
            await asyncio.sleep(0.1)
            waited += 0.1

        return (
            executor is None
            or getattr(executor, "status", CascadeRunStatus.IDLE)
            == CascadeRunStatus.IDLE
        )

    async def _cleanup_previous_turn(self, sm, session) -> None:
        """Ensure a reused session is genuinely idle before starting a new turn."""
        from cortex.config import CascadeRunStatus

        executor = session.executor
        executor_status = (
            getattr(executor, "status", CascadeRunStatus.IDLE)
            if executor is not None
            else CascadeRunStatus.IDLE
        )
        session_state = session.state
        prior_turn_active = (
            session_state in (
                CascadeRunState.RUNNING,
                CascadeRunState.BUSY,
                CascadeRunState.CANCELING,
            )
            or executor_status != CascadeRunStatus.IDLE
        )
        if not prior_turn_active:
            return

        logger.warning(
            "Session %s has unfinished prior turn: session=%s executor=%s",
            session.cascade_id[:8],
            session_state.value,
            executor_status.value,
        )

        runner_task = getattr(session, "active_runner_task", None)
        if runner_task is not None and not runner_task.done():
            runner_task.cancel()

        if executor is not None and executor_status != CascadeRunStatus.IDLE:
            executor.cancel(superseded=True)

        if session.state == CascadeRunState.BUSY:
            session.transition_to(CascadeRunState.RUNNING)
        if session.state in (CascadeRunState.RUNNING, CascadeRunState.BUSY):
            session.transition_to(CascadeRunState.CANCELING)

        old_executor = session.executor
        if not await self._wait_for_turn_shutdown(
            session,
            old_executor,
            runner_task=runner_task,
        ):
            stuck_status = getattr(
                old_executor,
                "status",
                CascadeRunStatus.RUNNING,
            )
            logger.warning(
                "Session %s: prior turn still active after cancel wait (executor=%s, task_done=%s) — forcing takeover",
                session.cascade_id[:8],
                stuck_status.value,
                True if runner_task is None else runner_task.done(),
            )
            # Force the old executor to IDLE so we can proceed.
            # The old runner_task (already cancelled + superseded) will
            # finish its cleanup in the background safely.
            if old_executor is not None:
                old_executor._status = CascadeRunStatus.IDLE
                old_executor._canceled = True
                old_executor._cancel_superseded = True

        if session.state != CascadeRunState.IDLE:
            sm.finish_session(session.cascade_id)
        session.clear_cancel()
        # Mark the old runner as superseded so its finally block
        # skips finish_session() and doesn't kill the new turn.
        session.active_runner_task = None

    async def _prepare_session_and_executor(self):
        """Get a session, enforce single active turn, and return its executor."""
        sm = get_session_manager(checkpoint_dir=str(CORTEX_DIR / "checkpoints"))
        session = sm.get_or_create(
            cascade_id=self.cascade_id,
            mode=self.mode,
            model=self.model,
            agent_id=self.agent_id,
        )
        self.cascade_id = session.cascade_id
        self._session = session
        session.mode = self.mode
        if self.model:
            session.model = self.model
        if self.agent_id:
            session.agent_id = self.agent_id

        runtime_context = dict(getattr(session, "runtime_context", {}) or {})
        if self.system_prompt_append:
            runtime_context["system_prompt_append"] = self.system_prompt_append
        else:
            runtime_context.setdefault("system_prompt_append", "")
        if self.storage_scope:
            runtime_context["storage_scope"] = dict(self.storage_scope)
        else:
            runtime_context.setdefault("storage_scope", {})
        if self.allowed_tools:
            runtime_context["allowed_tools"] = list(self.allowed_tools)
        else:
            runtime_context.setdefault("allowed_tools", [])
        if self.skills:
            runtime_context["skills"] = list(self.skills)
        else:
            runtime_context.setdefault("skills", [])
        if self.public_base_url:
            runtime_context["public_base_url"] = self.public_base_url
        else:
            runtime_context.setdefault("public_base_url", "")
        if self.workdir:
            runtime_context["workdir"] = self.workdir
        else:
            runtime_context.setdefault("workdir", "")
        session.runtime_context = runtime_context
        sm.persist_session(session)

        from cortex.config import CascadeRunStatus

        executor_status = (
            getattr(session.executor, "status", CascadeRunStatus.IDLE)
            if session.executor is not None
            else CascadeRunStatus.IDLE
        )
        prior_turn_active = (
            session.state in (
                CascadeRunState.RUNNING,
                CascadeRunState.BUSY,
                CascadeRunState.CANCELING,
            )
            or executor_status != CascadeRunStatus.IDLE
        )

        if prior_turn_active:
            if getattr(self, "is_background", False):
                logger.debug(
                    "Session %s active (%s/%s), skipping background task",
                    session.cascade_id[:8],
                    session.state.value,
                    executor_status.value,
                )
                raise ChildProcessError("CASCADE_BUSY_SKIP")
            await self._cleanup_previous_turn(sm, session)

        if not sm.start_session(session.cascade_id):
            raise RuntimeError(
                f"⚠️ 当前会话尚未就绪，请稍候再发 (session state: {session.state.value})"
            )
        session.start_new_turn_buffer()
        session.active_runner_task = asyncio.current_task()

        if session.executor is None:
            executor = self._build_executor(session)
            # ── Session recovery: seed trajectory with frontend history ──
            # When the server restarts, in-memory sessions are lost. The frontend
            # still has the full conversation and sends it via `messages`. We inject
            # these historical messages into the new trajectory so the model sees
            # the conversation context from previous turns.
            if self.history_messages:
                # Ensure trajectory exists (normally lazy-created in execute_async)
                if executor._trajectory is None:
                    from cortex.trajectory import CortexTrajectory, TrajectoryType
                    executor._trajectory = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
                
                # Check gate: only seed if the trajectory is effectively 'empty'
                if not getattr(executor._trajectory, "steps", None):
                    self._seed_trajectory_from_history(executor._trajectory, self.history_messages)
                else:
                    logger.debug("Skipped seeding frontend history_msgs because trajectory already has %d restored steps", len(executor._trajectory.steps))
        else:
            executor = session.executor
            model_cfg = _resolve_model_selection(self.model)
            if (
                model_cfg["raw_model"] != executor.config.model
                or (model_cfg["api_key"] or DEFAULT_API_KEY) != executor.config.api_key
                or (model_cfg["api_base"] or DEFAULT_API_BASE) != executor.config.api_base
            ):
                executor.config.model = model_cfg["raw_model"]
                executor.config.api_key = model_cfg["api_key"] or DEFAULT_API_KEY
                executor.config.api_base = model_cfg["api_base"] or DEFAULT_API_BASE
                executor.llm_client = executor._create_llm_client()
            self._apply_request_prompt_context(executor.config)
            self._apply_profile_config(executor.config, session)  # ← every turn
            self._configure_executor_callbacks(executor)

        # Ensure notification manager is always available (both new & reused paths)
        if "notification_manager" not in executor._execution_context.metadata:
            executor._execution_context.metadata["notification_manager"] = _notification_manager
        executor._execution_context.metadata["cascade_session"] = session
        executor._execution_context.metadata["sse_emit"] = self._emit

        if executor.config.mode != self.mode:
            executor.set_mode(self.mode)

        return sm, session, executor

    async def _run(self, msg: str) -> None:
        session = None
        sm = None
        current_task = asyncio.current_task()
        exec_task = None
        try:
            sm, session, executor = await self._prepare_session_and_executor()

            self._emit(SSEEvent.CASCADE_ID, self.cascade_id)

            # Wrap execute_async in a task so we can decouple "result ready"
            # (executor becomes IDLE) from "tail cleanup done" (task returns).
            exec_task = asyncio.create_task(
                executor.execute_async(msg, images=self._images)
            )

            def _drain_background_result(task: asyncio.Task) -> None:
                with contextlib.suppress(asyncio.CancelledError):
                    exc = task.exception()
                    if exc is not None:
                        logger.warning(
                            "Executor task failed after SSE response closed: %s",
                            exc,
                            exc_info=(type(exc), exc, exc.__traceback__),
                        )

            exec_task.add_done_callback(_drain_background_result)

            # Concurrently watch for executor going IDLE.
            from cortex.config import CascadeRunStatus

            async def _watch_idle():
                while not exec_task.done():
                    if getattr(executor, "status", None) == CascadeRunStatus.IDLE:
                        return
                    await asyncio.sleep(0.05)

            watcher = asyncio.create_task(_watch_idle())

            # Wait for the FIRST of: exec_task done, or executor IDLE
            await asyncio.wait(
                {exec_task, watcher},
                return_when=asyncio.FIRST_COMPLETED,
            )

            # Retrieve result if available
            result = None
            if exec_task.done():
                result = exec_task.result()
            elif not self._has_user_visible_output:
                result = await exec_task

            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher

            session.turn_count += 1
            if result is not None:
                self._emit(SSEEvent.FINAL, result)

        except ChildProcessError as e:
            if str(e) == "CASCADE_BUSY_SKIP":
                self._done = True
                return
            logger.error(f"Agent worker error: {e}", exc_info=True)
            self._emit(SSEEvent.ERROR, str(e))
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            logger.error(f"Agent worker error: {e}", exc_info=True)
            self._emit(SSEEvent.ERROR, str(e))
        finally:
            if session and sm:
                if getattr(session, "active_runner_task", None) is current_task:
                    sm.finish_session(session.cascade_id)
            self._emit(SSEEvent.DONE, "")
            if session and getattr(session, "active_runner_task", None) is current_task:
                session.active_runner_task = None
            self._done = True

    def _on_llm_chunk(self, chunk_type: str, chunk_data: Any) -> None:
        self._emit(chunk_type, chunk_data)

    def _on_start(self, step: CortexTrajectoryStep) -> None:
        if step.tool_call:
            name = step.tool_call.function.name
            args = step.tool_call.function.parsed_arguments()
            self._emit(SSEEvent.TOOL_CALL, {
                "stepIndex": step.step_number,
                "toolType": name,
                "status": 1,
                "title": name,
                "arguments": json.dumps(args, ensure_ascii=False)[:500],
            })

    def _on_done(self, step: CortexTrajectoryStep) -> None:
        if step.tool_call:
            name = step.tool_call.function.name
            ok = step.status.value == "done"
            out = (step.output or "")[:8000]
            meta = step.metadata or {}
            self._emit(SSEEvent.TOOL_CALL, {
                "stepIndex": step.step_number,
                "toolType": name,
                "status": 3 if ok else 5,
                "title": name,
                "content": out,
                "durationMs": round(step.duration_ms, 2),
                "commandId": meta.get("command_id"),
                "awaitingAnswer": bool(meta.get("awaiting_answer")),
                "question": meta.get("question"),
                "options": meta.get("options"),
            })
            # When finish/inform tool delivers content, build a rich
            # markdown response that includes recent command outputs.
            if name in (BuiltinTool.FINISH, BuiltinTool.INFORM) and ok and out:
                rich = self._build_rich_response(out)
                self._emit("replace_content", rich)
            elif name == BuiltinTool.ASK_USER_QUESTION and ok and out:
                # Only emit replace_content when there are no interactive options
                # (when options exist, the interactive card handles the display)
                if not meta.get("options"):
                    self._emit("replace_content", out)

    def _build_rich_response(self, finish_message: str) -> str:
        """Build a markdown response combining recent command outputs with the finish message."""
        # If the finish message is already a rich formatted answer (has markdown
        # headers, tables, lists, etc.), don't prepend raw tool outputs — the
        # model has already structured the data nicely.
        rich_markers = ("#", "|", "- ", "1.", "```")
        if any(marker in finish_message for marker in rich_markers):
            return finish_message

        parts: list[str] = []
        if self._session and self._session.executor and self._session.executor.trajectory:
            traj = self._session.executor.trajectory
            # Walk backwards to find outputs from the current turn only
            # (stop at the last user_input step)
            for s in reversed(traj.steps):
                if s.step_type.value == "user_input":
                    break
                # Only include run_command outputs with real data;
                # skip read_url_content (raw HTML is never useful to display)
                if (
                    s.output
                    and s.status.value == "done"
                    and s.step_type.value in ("run_command", "grep_search", "list_directory")
                ):
                    trimmed = s.output.strip()[:3000]
                    # Skip pure status messages with no real data
                    if trimmed.startswith("Command completed with exit code"):
                        lines = trimmed.split("\n", 2)
                        if len(lines) <= 1 or not lines[-1].strip() or lines[-1].strip() == "(no output)":
                            continue
                        trimmed = "\n".join(lines[1:]).strip()
                        if trimmed.startswith("Output:"):
                            trimmed = trimmed[len("Output:"):].strip()
                        if not trimmed or trimmed == "(no output)":
                            continue
                    parts.insert(0, f"```\n{trimmed}\n```")

        parts.append(finish_message)
        return "\n\n".join(parts)

    def _on_llm(self, result) -> None:
        """Emit real-time token usage to frontend (Claude Code StatusLine-inspired)."""
        if result and hasattr(result, 'usage') and result.usage:
            executor = getattr(self._session, 'executor', None) if self._session else None
            total_prompt = getattr(executor, '_total_prompt_tokens', 0) if executor else 0
            total_completion = getattr(executor, '_total_completion_tokens', 0) if executor else 0
            self._emit(SSEEvent.TOKEN_USAGE, {
                "prompt_tokens": result.usage.prompt_tokens,
                "completion_tokens": result.usage.completion_tokens,
                "total_prompt": total_prompt,
                "total_completion": total_completion,
                "model": getattr(result, 'model', '') or '',
                "cache_read": getattr(result.usage, 'cache_read_tokens', 0) or 0,
                "cache_write": getattr(result.usage, 'cache_creation_tokens', 0) or 0,
            })


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# FastAPI App
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


async def _session_cleanup_loop(interval: float = 600, max_idle: float = 3600):
    """Periodically remove idle sessions to bound memory usage."""
    while True:
        await asyncio.sleep(interval)
        try:
            sm = get_session_manager()
            removed = sm.cleanup_stale(max_idle_seconds=max_idle)
            if removed:
                logger.info("Session cleanup: removed %d stale sessions", removed)
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            logger.warning("Session cleanup error: %s", e)


def _phase6_signal_ports() -> list[int]:
    """
    Ports for the Phase 6 HTTP beacon.

    Default ``9333`` may be occupied by Cursor/Electron remote debugging on
    ``127.0.0.1:9333`` while still allowing a bind on ``0.0.0.0`` — local
    clients would then hit the wrong listener. We try ``9333`` then ``19333``.

    Override with ``CORTEX_PHASE6_PORT`` (comma-separated), e.g. ``9333`` or ``19333``.
    """
    raw = (os.environ.get("CORTEX_PHASE6_PORT") or "").strip()
    if raw:
        return [int(x.strip()) for x in raw.split(",") if x.strip()]
    return [9333, 19333]


async def _start_phase6_signal_server() -> tuple[asyncio.AbstractServer, int] | None:
    """
    Minimal HTTP beacon — Phase 6 handshake (VoiceStreamSTT + sleep/cron tools).
    GET any path → JSON status (includes bound ``port``). Returns ``None`` if no port worked.
    """

    def _make_handler(listen_port: int):
        async def _handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            # Drain HTTP request headers (do not use read(n) with large n — can stall).
            try:
                await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=4.0)
            except (
                asyncio.TimeoutError,
                asyncio.IncompleteReadError,
                asyncio.LimitOverrunError,
                EOFError,
            ):
                buf = b""
                for _ in range(256):
                    line = await reader.readline()
                    if not line:
                        break
                    buf += line
                    if buf.endswith(b"\r\n\r\n") or len(buf) > 65536:
                        break
            except Exception:
                pass

            payload_obj = {
                "phase": 6,
                "voice": "VoiceStreamSTT",
                "tools": ["sleep_tool", "schedule_cron"],
                "port": listen_port,
            }
            payload = (json.dumps(payload_obj, ensure_ascii=False) + "\n").encode("utf-8")
            header = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/json; charset=utf-8\r\n"
                b"Connection: close\r\n"
                b"Content-Length: "
                + str(len(payload)).encode()
                + b"\r\n\r\n"
            )
            writer.write(header + payload)
            await writer.drain()
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

        return _handler

    for port in _phase6_signal_ports():
        try:
            srv = await asyncio.start_server(_make_handler(port), "127.0.0.1", port)
            return srv, port
        except OSError as e:
            logger.debug("Phase 6 signal try port %s: %s", port, e)
            continue
    logger.warning(
        "Phase 6 signal server could not bind (tried %s) — non-fatal",
        _phase6_signal_ports(),
    )
    return None


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    cleanup_task = asyncio.create_task(_session_cleanup_loop())
    _scheduler = None
    
    # Fire and forget recovery for abruptly interrupted sessions
    try:
        from cortex.session import get_session_manager
        from cortex.recovery import AutoRecoveryManager
        asyncio.create_task(
            AutoRecoveryManager.start_auto_recovery(
                session_manager=get_session_manager(checkpoint_dir=str(CORTEX_DIR / "checkpoints")),
                base_runner_cls=StreamingAgentRunner,
                notification_manager=_notification_manager,
                hours_limit=2.0
            )
        )
    except Exception as e:
        logger.error(f"Auto recovery dispatch failed: {e}")
        
    try:
        get_arena_manager(storage_dir=str(ARENAS_DIR))
        _connect_task = asyncio.create_task(_mcp_manager.connect_all_async())
        await _connect_task
    except (Exception, BaseException) as e:
        logger.error(f"MCP startup connection failed (non-fatal): {e}")

    # Start the Scheduler — production-grade async dispatch engine
    try:
        from cortex.scheduler import Scheduler

        _scheduler = Scheduler(
            arena_manager=get_arena_manager(storage_dir=str(ARENAS_DIR)),
            run_turns_fn=_run_arena_turns,
            load_profiles_fn=_load_agent_profiles,
            run_planner_fn=_run_proactive_planner,
            store_path=str(ARENAS_DIR / "scheduler.db"),
            poll_interval_seconds=15.0,
            max_concurrent=3,
            job_timeout_seconds=300.0,
        )
        await _scheduler.start()
        app.state.scheduler = _scheduler
        app.state.run_proactive_planner = _run_proactive_planner
        logger.warning("Scheduler started (concurrent dispatch engine)")
    except (Exception, BaseException) as e:
        if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
        logger.error(f"Scheduler startup failed (non-fatal): {e}")

    # ── Global Memory Manager (for REST API) ──
    try:
        _mem_config = CascadeConfig()
        _mem_config.workspace_paths = [str(Path.home())]
        _mem_config.memory_file = str(CORTEX_DIR / "memories")
        _mem_config.core_memory_file = str(CORTEX_DIR / "core_memory.json")
        app.state.memory_manager = build_memory_manager(_mem_config)
        logger.warning("Global MemoryManager initialized")
        if _scheduler and _scheduler.state.store:
            ensure_nightly_planner_schedule(_scheduler.state.store, time_of_day="22:00")
    except (OSError, ImportError, ValueError) as e:
        logger.error(f"MemoryManager init failed (non-fatal): {e}")
        app.state.memory_manager = None

    # Cortex Bridge — IDE WebSocket (cursor / LSP → LLM context)
    _bridge_ws_server = None
    try:
        from cortex.bridge.server import get_bridge_server

        _bridge = get_bridge_server()
        _bridge_ws_server = await _bridge.start()
        if _bridge_ws_server:
            app.state.bridge_ws_server = _bridge_ws_server
            logger.warning("Cortex Bridge WebSocket listening (IDE eye-track)")
    except (Exception, BaseException) as e:
        if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
        logger.error("Bridge server startup failed (non-fatal): %s", e)

    _phase6_result = await _start_phase6_signal_server()
    if _phase6_result:
        _phase6_srv, _phase6_port = _phase6_result
        app.state.phase6_signal_server = _phase6_srv
        logger.warning(
            "Phase 6 beacon: http://127.0.0.1:%s (VoiceStream + Sleep/Cron ready)",
            _phase6_port,
        )

    try:
        yield
    finally:
        _phase6_done = getattr(app.state, "phase6_signal_server", None)
        if _phase6_done:
            _phase6_done.close()
            try:
                await _phase6_done.wait_closed()
            except (OSError, asyncio.CancelledError) as e:
                logger.debug("Phase 6 signal server shutdown: %s", e)
        if getattr(app.state, "bridge_ws_server", None):
            try:
                app.state.bridge_ws_server.close()
                await app.state.bridge_ws_server.wait_closed()
            except (OSError, asyncio.CancelledError) as e:
                logger.debug("Bridge WebSocket shutdown: %s", e)
        if _scheduler:
            try:
                await _scheduler.stop(timeout=15.0)
            except (OSError, asyncio.TimeoutError) as e:
                logger.warning("Scheduler shutdown error: %s", e)
        cleanup_task.cancel()
        try:
            await _mcp_manager.disconnect_all_async()
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            logger.debug(f"MCP shutdown cleanup note: {e}")


app = FastAPI(
    title="Mimosa Server",
    description=(
        "Mimosa — Production-grade AI Agent 框架后端。\n\n"
        "提供 REST + SSE 流式接口，覆盖对话、记忆、工具、多 Agent 竞技场、定时任务等能力。\n\n"
        "- **对话引擎**: `/v1/chat/completions` SSE 流式输出\n"
        "- **记忆系统**: Core Memory (始终注入) + Archival Memory (向量搜索)\n"
        "- **多 Agent**: Arena 协作空间，支持 Handoff / Round-Robin 编排\n"
        "- **定时任务**: Cron / 间隔 / 一次性调度\n"
        "- **工具系统**: 50+ 内置工具 + MCP 扩展\n"
    ),
    version=_MIMOSA_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_tags=[
        {"name": "auth", "description": "认证与令牌管理"},
        {"name": "chat", "description": "对话引擎 (SSE 流式)"},
        {"name": "memories", "description": "Archival Memory 增删改查"},
        {"name": "skills", "description": "Agent 技能管理"},
        {"name": "notify", "description": "通知中心"},
        {"name": "agent_profiles", "description": "Agent 角色配置"},
        {"name": "webhook", "description": "外部事件触发"},
        {"name": "mcp", "description": "Model Context Protocol 集成"},
        {"name": "tts", "description": "语音合成 (TTS)"},
        {"name": "cascade", "description": "会话/级联生命周期管理"},
        {"name": "schedules", "description": "定时任务 CRUD"},
        {"name": "arenas", "description": "多 Agent 竞技场"},
        {"name": "config", "description": "系统配置"},
    ],
    lifespan=lifespan,
)


# ── Auth middleware ──


# BearerTokenMiddleware is now imported from cortex.auth
app.add_middleware(BearerTokenMiddleware, token=AUTH_TOKEN)

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*", "Authorization"],
    expose_headers=["*", "X-Request-ID", "X-Response-Time"],
)


# ── Request ID + Response Time middleware ──

class RequestContextMiddleware(BaseHTTPMiddleware):
    """Adds X-Request-ID and X-Response-Time to every response."""

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())[:8]
        request.state.request_id = request_id
        t0 = time.monotonic()
        response = await call_next(request)
        elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Response-Time"] = f"{elapsed_ms}ms"
        return response

app.add_middleware(RequestContextMiddleware)


# ── Register modular route modules ──
from routes.auth import router as _auth_router
from routes.memories import router as _memories_router
from routes.skills import router as _skills_router
from routes.notify import router as _notify_router
from routes.agent_profiles import router as _agent_profiles_router
from routes.webhook import router as _webhook_router
from routes.mcp import router as _mcp_router
from routes.tts import router as _tts_router
from routes.cascade import router as _cascade_router
from routes.schedules import router as _schedules_router
from routes.arenas import router as _arenas_router
from routes.chats import router as _chats_router
from routes.app import router as _app_router
from routes.wechat_login import router as _wechat_login_router

app.include_router(_auth_router)
app.include_router(_memories_router)
app.include_router(_skills_router)
app.include_router(_notify_router)
app.include_router(_agent_profiles_router)
app.include_router(_webhook_router)
app.include_router(_mcp_router)
app.include_router(_tts_router)
app.include_router(_cascade_router)
app.include_router(_schedules_router)
app.include_router(_arenas_router)
app.include_router(_chats_router)
app.include_router(_app_router)
app.include_router(_wechat_login_router)

if os.environ.get("MIMOSA_ENABLE_DEBUG_ROUTES", "").strip().lower() in ("1", "true", "yes", "on"):
    from routes.debug import router as _debug_router

    app.include_router(_debug_router)



# ── Health ──

@app.get("/health")
async def health():
    import resource
    mem_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)
    session_count = len(get_session_manager()._sessions) if get_session_manager() else 0
    arena_count = len(get_arena_manager()._arenas) if get_arena_manager() else 0
    return {
        "status": "ok",
        "version": _MIMOSA_VERSION,
        "mode": "cascade",
        "uptime_seconds": round(time.time() - _server_start_time, 1),
        "active_sessions": session_count,
        "active_arenas": arena_count,
        "scheduler_running": hasattr(app.state, "scheduler") and getattr(app.state.scheduler, "running", False),
        "mcp_connections": len(_mcp_manager.get_server_states()) if _mcp_manager else 0,
        "memory_mb": round(mem_mb, 1),
    }





# ── File System ──

@app.get("/v1/fs")
async def serve_local_file(path: str):
    """Serve a local file if it is within allowed workspace/temporary boundaries."""
    if not path or not os.path.exists(path):
        return JSONResponse({"error": "File not found"}, status_code=404)
        
    resolved = os.path.abspath(path)
    if not os.path.isfile(resolved):
        return JSONResponse({"error": "Not a file"}, status_code=400)
        
    env_roots = os.environ.get("CORTEX_ALLOWED_FS_ROOTS", "~/Desktop,~/Downloads,~/Documents,~/Pictures,~/tmp")
    allowed_roots = [
        os.path.abspath(os.getcwd()),
        "/tmp",
        os.path.abspath(os.path.expanduser("~/.gemini")),
    ]
    for r in env_roots.split(","):
        if r.strip():
            allowed_roots.append(os.path.abspath(os.path.expanduser(r.strip())))

    # Broaden access to the real user home derived from cwd. This intentionally
    # exposes the full home directory to /v1/fs so macOS app-container $HOME
    # overrides do not hide files that live outside the container path.
    import re
    cwd = os.getcwd()
    m = re.match(r'^(/Users/[^/]+)', cwd) or re.match(r'^(/home/[^/]+)', cwd)
    if m:
        allowed_roots.append(m.group(1))

    # Dynamically inject workdirs from all active sessions
    try:
        from cortex.session import get_session_manager
        sm = get_session_manager()

        # 1. In-memory sessions
        with sm._lock:
            for state_session in sm._sessions.values():
                wd = state_session.runtime_context.get("workdir")
                if wd and isinstance(wd, str):
                    allowed_roots.append(os.path.abspath(wd))

        # 2. Persisted sessions (for lazy-load before first chat)
        if sm._db is not None:
            for meta in sm._db.list_sessions():
                raw_ctx = meta.get("execution_context", {})
                if isinstance(raw_ctx, str):
                    import json
                    try:
                        ctx = json.loads(raw_ctx)
                    except:
                        ctx = {}
                else:
                    ctx = raw_ctx
                if isinstance(ctx, dict):
                    wd = ctx.get("workdir")
                    if wd and isinstance(wd, str):
                        allowed_roots.append(os.path.abspath(wd))
    except Exception as e:
        logger.warning("Error fetching session workdirs for fs proxy: %s", e)
    
    is_allowed = any(resolved.startswith(root + os.sep) or resolved == root for root in allowed_roots)
    if not is_allowed:
        return JSONResponse({"error": "Path access denied"}, status_code=403)
        
    return FileResponse(resolved)


def _proxy_image_host_allowed(hostname: str) -> bool:
    """Allow only known image CDN hosts (SSRF guard for /v1/proxy-image)."""
    h = (hostname or "").lower()
    if not h or h == "localhost":
        return False
    for suffix in (
        ".baidu.com",
        ".bdimg.com",
        ".bdstatic.com",
        ".xhscdn.com",
        ".xiaohongshu.com",
        ".127.net",
        ".qpic.cn",
        ".gtimg.cn",
    ):
        if h.endswith(suffix) or h == suffix[1:]:
            return True
    return False


def _proxy_image_referer(parsed) -> str:
    host = (parsed.hostname or "").lower()
    if "xiaohongshu" in host or "xhscdn" in host or host.endswith(".127.net"):
        return "https://www.xiaohongshu.com/"
    return "https://baike.baidu.com/"


@app.get("/v1/proxy-image")
async def proxy_remote_image(url: str):
    """Fetch a remote image with browser-like headers (Referer) for hotlink-protected CDNs.

    Requires Bearer auth. Only http(s) URLs with allowlisted hosts are permitted.
    """
    raw = unquote((url or "").strip())
    if not raw:
        return JSONResponse({"error": "missing url"}, status_code=400)
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return JSONResponse({"error": "invalid scheme"}, status_code=400)
    if not _proxy_image_host_allowed(parsed.hostname or ""):
        return JSONResponse({"error": "host not allowed"}, status_code=403)

    referer = _proxy_image_referer(parsed)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": referer,
    }
    timeout = httpx.Timeout(20.0, connect=10.0)
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=20),
        ) as client:
            r = await client.get(raw, headers=headers)
    except httpx.HTTPError as e:
        logger.warning("proxy-image fetch failed: %s", e)
        return JSONResponse({"error": "upstream fetch failed"}, status_code=502)

    if not _proxy_image_host_allowed(r.url.host or ""):
        return JSONResponse({"error": "redirect target not allowed"}, status_code=502)
    if r.status_code != 200:
        return JSONResponse(
            {"error": "upstream failed", "status": r.status_code},
            status_code=502,
        )

    body = r.content
    if len(body) > 15 * 1024 * 1024:
        return JSONResponse({"error": "response too large"}, status_code=413)

    ct = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ct and not (
        ct.startswith("image/")
        or ct in ("application/octet-stream", "binary/octet-stream")
    ):
        return JSONResponse({"error": "not an image"}, status_code=502)

    return Response(
        content=body,
        media_type=ct if ct.startswith("image/") else "image/jpeg",
    )


# ── Models ──

@app.get("/v1/models")
async def list_models():
    return {"data": MODEL_OPTIONS}


@app.post("/v1/providers/reload")
async def reload_providers():
    """Hot-reload providers from .env without restarting the server."""
    global _provider_cfgs, _provider_cfg_map, _active_provider_cfg
    global MODEL_OPTIONS, DEFAULT_API_BASE, DEFAULT_API_KEY

    # Re-read .env file (override=True to pick up changes)
    load_dotenv(BASE_DIR / ".env", override=True)

    (
        _provider_cfgs,
        _provider_cfg_map,
        _active_provider_cfg,
        MODEL_OPTIONS,
        DEFAULT_API_BASE,
        DEFAULT_API_KEY,
    ) = init_providers()

    return {
        "status": "ok",
        "active_provider": _active_provider_cfg.get("provider", ""),
        "providers": [cfg["provider"] for cfg in _provider_cfgs],
        "model_count": len(MODEL_OPTIONS),
    }


# ── Env Config ──

@app.get("/v1/env", tags=["config"])
async def get_env():
    """Read the .env file content for web UI editing."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return {"content": "", "exists": False}
    content = env_path.read_text("utf-8")
    return {"content": content, "exists": True}


@app.post("/v1/env", tags=["config"])
async def save_env(request: Request):
    """Write the .env file and hot-reload providers."""
    global _provider_cfgs, _provider_cfg_map, _active_provider_cfg
    global MODEL_OPTIONS, DEFAULT_API_BASE, DEFAULT_API_KEY

    body = await request.json()
    content = body.get("content", "")

    env_path = BASE_DIR / ".env"
    env_path.write_text(content, "utf-8")

    # Hot-reload: re-read .env and reinitialize providers
    load_dotenv(env_path, override=True)
    (
        _provider_cfgs,
        _provider_cfg_map,
        _active_provider_cfg,
        MODEL_OPTIONS,
        DEFAULT_API_BASE,
        DEFAULT_API_KEY,
    ) = init_providers()

    return {
        "status": "ok",
        "active_provider": _active_provider_cfg.get("provider", ""),
        "providers": [cfg["provider"] for cfg in _provider_cfgs],
        "model_count": len(MODEL_OPTIONS),
    }


# ── Chat Completions (SSE) ──

def _sse_event(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _format_sse_event(cascade_id: str, etype: str, edata) -> str | None:
    """Format a single SSE event by type. Returns None for events that don't produce SSE output."""
    if etype == "cascade_id":
        return _sse_event({"cascade_id": edata, "choices": [{"delta": {}}]})
    elif etype == "content":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"content": edata}}]})
    elif etype == "replace_content":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"replace_content": edata}}]})
    elif etype == "thinking":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"thought": edata}}]})
    elif etype == "tool_call":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"tool_call": edata}}]})
    elif etype == "final":
        # Engine internally catches errors and returns "Error: ..." as result.
        # Push it as content so the frontend always shows *something*.
        text = str(edata or "")
        if not text:
            return None
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"replace_content": text}}]})
    elif etype == "error":
        return _sse_event({"cascade_id": cascade_id, "choices": [{"delta": {"content": f"\n\n❌ Error: {edata}"}}]})
    elif etype == "token_usage":
        return _sse_event({"cascade_id": cascade_id, "token_usage": edata})
    return None


_room_orchestrator = ArenaOrchestrator()
_work_coordinator = ()


def _default_model_id() -> str:
    return MODEL_OPTIONS[0]["id"] if MODEL_OPTIONS else ""


def _parse_participant_kind(raw_kind: str) -> ParticipantKind:
    try:
        return ParticipantKind((raw_kind or "user").strip().lower())
    except ValueError:
        raise ValueError(f"Unsupported participant kind: {raw_kind}")


def _parse_orchestration_policy(raw_policy: str) -> OrchestrationPolicy:
    try:
        return OrchestrationPolicy((raw_policy or "handoff").strip().lower())
    except ValueError:
        raise ValueError(f"Unsupported orchestration policy: {raw_policy}")


def _parse_room_mode(raw_mode: str) -> ArenaMode:
    try:
        return ArenaMode((raw_mode or "discuss").strip().lower())
    except ValueError:
        raise ValueError(f"Unsupported arena mode: {raw_mode}")


def _format_room_sse_event(event) -> str:
    return _sse_event({"room_event": event.to_dict()})


def _participant_storage_scope(arena: Arena, participant_id: str) -> dict[str, str]:
    participant_root = ARENAS_DIR / arena.arena_id / "participants" / participant_id
    return {
        "root_dir": str(participant_root),
        "memory_dir": str(participant_root / "memories"),
        "core_memory_file": str(participant_root / "core_memory.json"),
        "checkpoint_dir": str(participant_root / "checkpoints"),
    }


def _validate_arena_participants(participants: Any) -> None:
    """Pre-validate participant list without mutating any arena. Raises ValueError."""
    if not isinstance(participants, list):
        return
    for item in participants:
        if not isinstance(item, dict):
            continue
        profile_id = str(item.get("agent_profile_id") or "").strip()
        if profile_id and not _get_agent_profile(profile_id):
            raise ValueError(f"agent profile not found: {profile_id}")


def _apply_arena_participants(arena: Arena, participants: Any) -> None:
    if not isinstance(participants, list):
        return

    existing_profile_ids: set[str] = set()
    existing_names: set[str] = set()
    for p in arena.participants.values():
        pid = (p.metadata or {}).get("agent_profile_id", "")
        if pid:
            existing_profile_ids.add(pid)
        existing_names.add(p.name.lower())

    for item in participants:
        if not isinstance(item, dict):
            continue
        profile_id = str(item.get("agent_profile_id") or "").strip()
        profile = _get_agent_profile(profile_id) if profile_id else None
        if profile_id and not profile:
            raise ValueError(f"agent profile not found: {profile_id}")

        if profile_id and profile_id in existing_profile_ids:
            continue

        kind_raw = str(item.get("kind") or ("agent" if profile else "user"))
        kind = _parse_participant_kind(kind_raw)
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if profile:
            metadata = {
                **dict(profile.get("metadata") or {}),
                **metadata,
                "agent_profile_id": profile["agent_id"],
                "agent_profile_name": profile["name"],
                "agent_profile_avatar": profile.get("avatar", ""),
                "agent_profile_tags": list(profile.get("tags") or []),
                "agent_profile_snapshot": {
                    "agent_id": profile["agent_id"],
                    "name": profile["name"],
                    "model": profile["model"],
                    "role_prompt": profile["role_prompt"],
                    "avatar": profile.get("avatar", ""),
                    "tags": list(profile.get("tags") or []),
                },
            }

        name = str(item.get("name") or (profile["name"] if profile else kind.value.title())).strip() or kind.value.title()
        if name.lower() in existing_names and kind == ParticipantKind.AGENT:
            continue

        arena.add_participant(
            name=name,
            kind=kind,
            role_prompt=str(item.get("role_prompt") or (profile["role_prompt"] if profile else "")),
            model=str(item.get("model") or (profile["model"] if profile else "")),
            metadata=metadata,
        )
        if profile_id:
            existing_profile_ids.add(profile_id)
        existing_names.add(name.lower())

    if not any(p.kind == ParticipantKind.USER for p in arena.participants.values()):
        arena.add_participant(name="User", kind=ParticipantKind.USER)


def _sync_task_room_view(task_id: str) -> None:
    task = get_task_manager(storage_dir=TASKS_DIR).get_task(task_id)
    if not task or not task.linked_arena_id:
        return
    arena = get_arena_manager(storage_dir=ARENAS_DIR).get_arena(task.linked_arena_id)
    if not arena:
        return
    _work_coordinator.sync_room_view(task, arena)


async def _run_arena_turns(
    arena: Arena,
    turns: int = 1,
    participant_ids: list[str] | None = None,
) -> list[dict]:
    generated_messages: list[dict] = []
    for _turn_idx in range(turns):
        if arena.discussion_status == DiscussionStatus.CONCLUDED:
            break
        ids_for_turn = participant_ids if _turn_idx == 0 else None
        speakers = _room_orchestrator.choose_next_speakers(
            arena,
            turns=1,
            participant_ids=ids_for_turn,
        )
        if not speakers:
            if not generated_messages:
                arena.append_event(
                    "orchestrator.idle",
                    {"reason": "no_agent_participants"},
                )
            break
        speaker = speakers[0]
        if not speaker.cascade_id:
            speaker.cascade_id = uuid.uuid4().hex[:16]
        storage_scope = _participant_storage_scope(arena, speaker.participant_id)

        # Each arena turn gets a fresh cascade_id so the executor starts
        # with an empty trajectory. Context is managed by the arena's
        # layered memory system (ContextAssembler + transcript), not by
        # executor trajectory accumulation.
        turn_cascade_id = uuid.uuid4().hex[:16]

        chunks: list[str] = []
        final_text: dict[str, str] = {"value": ""}

        def _listener(etype: str, edata, participant=speaker) -> None:
            participant_payload = participant.to_dict()
            if etype == "content":
                text = str(edata or "")
                if text:
                    chunks.append(text)
                    arena.append_event(
                        "agent.turn.delta",
                        {
                            "participant": participant_payload,
                            "cascade_id": turn_cascade_id,
                            "text": text,
                        },
                    )
            elif etype == "thinking":
                arena.append_event(
                    "agent.turn.thinking",
                    {
                        "participant": participant_payload,
                        "cascade_id": turn_cascade_id,
                        "thought": edata,
                    },
                )
            elif etype == "tool_call":
                arena.append_event(
                    "agent.turn.tool_call",
                    {
                        "participant": participant_payload,
                        "cascade_id": turn_cascade_id,
                        "tool_call": edata,
                    },
                )
            elif etype == "error":
                arena.mark_participant_error(
                    participant,
                    cascade_id=turn_cascade_id,
                    error=str(edata),
                )
                arena.append_event(
                    "agent.turn.error",
                    {
                        "participant": participant_payload,
                        "cascade_id": turn_cascade_id,
                        "error": str(edata),
                    },
                )
            elif etype == "final":
                final_text["value"] = str(edata or "")

        arena.append_event(
            "orchestrator.turn.assigned",
            {"participant": speaker.to_dict()},
        )
        prompt = _room_orchestrator.build_turn_prompt(arena, speaker)
        arena.append_event(
            "agent.turn.started",
            {
                "participant": speaker.to_dict(),
                "cascade_id": turn_cascade_id,
            },
        )
        live_model = speaker.model
        profile_id = (speaker.metadata or {}).get("agent_profile_id", "")
        if profile_id:
            live_profile = _get_agent_profile(profile_id)
            if live_profile and live_profile.get("model"):
                live_model = live_profile["model"]
        runner = StreamingAgentRunner(
            model=live_model or _default_model_id(),
            cascade_id=turn_cascade_id,
            system_prompt_append=_room_orchestrator.build_system_prompt(arena, speaker),
            event_listener=_listener,
            storage_scope=storage_scope,
        )
        async for _ in runner.run_and_stream(prompt):
            pass

        raw_text = "".join(chunks).strip() or final_text["value"].strip()
        if raw_text:
            arena.mark_participant_recovered(speaker, reason="non_empty_output")
            clean_text, annotations = _room_orchestrator.extract_annotations(raw_text)
            handoff_name = annotations.get("handoff", "")
            msg_meta: dict[str, Any] = {"cascade_id": turn_cascade_id}
            if handoff_name:
                msg_meta["handoff_to"] = handoff_name
            for key in ("handoff_summary", "stance", "issue", "target", "resolution", "terminate"):
                if annotations.get(key):
                    msg_meta[key] = annotations[key]
            message = arena.append_message(
                speaker,
                clean_text,
                metadata=msg_meta,
            )
            signal = arena.record_discussion_signal(
                speaker,
                stance=annotations.get("stance", ""),
                issue=annotations.get("issue", ""),
                target=annotations.get("target", ""),
                resolution=annotations.get("resolution", ""),
                terminate=annotations.get("terminate", ""),
            )
            generated_messages.append(message.to_dict())
            arena.append_event(
                "agent.turn.completed",
                {
                    "participant": speaker.to_dict(),
                    "cascade_id": turn_cascade_id,
                    "message": message.to_dict(),
                    "handoff_to": handoff_name or None,
                    "signal": signal.to_dict() if signal else None,
                },
            )
        else:
            arena.mark_participant_silent(
                speaker,
                cascade_id=turn_cascade_id,
                reason="empty_output",
            )
            arena.append_event(
                "agent.turn.completed",
                {
                    "participant": speaker.to_dict(),
                    "cascade_id": turn_cascade_id,
                    "message": None,
                },
            )
    return generated_messages


def _save_uploaded_images(
    raw_images: list[dict],
) -> tuple[list[dict], list[str]]:
    """
    Persist base64-encoded images to a local uploads directory.

    Returns:
        (enriched_images, saved_paths)
        enriched_images — original dicts each with an added "local_path" key
        saved_paths     — list of absolute file paths (for injecting into user msg)
    """
    import base64 as _b64
    import mimetypes

    upload_dir = CORTEX_DIR / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    enriched: list[dict] = []
    saved_paths: list[str] = []

    for img in raw_images:
        try:
            ext = mimetypes.guess_extension(img["mime"]) or ".png"
            # Some systems map image/jpeg → .jpeg; normalise to .jpg
            if ext == ".jpeg":
                ext = ".jpg"
            filename = f"upload_{uuid.uuid4().hex[:12]}{ext}"
            filepath = upload_dir / filename
            filepath.write_bytes(_b64.b64decode(img["base64"]))
            enriched.append({**img, "local_path": str(filepath)})
            saved_paths.append(str(filepath))
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            logger.warning("Failed to save uploaded image: %s", e)
            enriched.append(img)

    return enriched, saved_paths


async def _transcribe_audio_asr(audio_data: dict) -> str:
    """Transcribe audio to text via SiliconFlow ASR API.

    Args:
        audio_data: {"base64": str, "mime": str, "duration": float}

    Returns:
        Transcribed text string, or "" on failure.
    """
    import base64 as _b64
    import tempfile
    import mimetypes

    api_key = os.environ.get("SILICON_API_KEY", "")
    if not api_key:
        logger.warning("ASR: SILICON_API_KEY not configured")
        return ""

    asr_model = os.environ.get("ASR_MODEL", "FunAudioLLM/SenseVoiceSmall")

    # Decode base64 audio to a temp file
    mime = audio_data.get("mime", "audio/webm")
    clean_mime = mime.split(";", 1)[0] if ";" in mime else mime
    ext = mimetypes.guess_extension(clean_mime) or ".webm"
    if ext == ".oga":
        ext = ".ogg"

    audio_bytes = _b64.b64decode(audio_data["base64"])
    audio_dir = CORTEX_DIR / "uploads"
    audio_dir.mkdir(parents=True, exist_ok=True)
    audio_path = audio_dir / f"voice_{uuid.uuid4().hex[:12]}{ext}"

    try:
        audio_path.write_bytes(audio_bytes)
        async with httpx.AsyncClient(timeout=30.0) as client:
            with open(audio_path, "rb") as f:
                files = {"file": (audio_path.name, f, clean_mime)}
                data = {"model": asr_model, "response_format": "json"}
                headers = {"Authorization": f"Bearer {api_key}"}
                resp = await client.post(
                    "https://api.siliconflow.cn/v1/audio/transcriptions",
                    headers=headers,
                    files=files,
                    data=data,
                )
            if resp.status_code == 200:
                result = resp.json()
                text = result.get("text", "").strip()
                logger.info("ASR (%s): %d bytes → %r", asr_model, len(audio_bytes), text[:60])
                return text
            else:
                logger.error("ASR API error %d: %s", resp.status_code, resp.text[:200])
                return ""
    except Exception as e:
        logger.error("ASR request failed: %s", e)
        return ""
    finally:
        # Clean up temp audio file
        try:
            audio_path.unlink(missing_ok=True)
        except OSError:
            pass

def _coerce_message_text(content: Any) -> str:
    """Flatten a request message content payload into plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text_parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                part_type = part.get("type")
                if part_type == "text":
                    text = part.get("text", "")
                    if text:
                        text_parts.append(str(text))
                elif part_type == "image_url":
                    url_info = part.get("image_url", {})
                    if isinstance(url_info, dict):
                        url_val = url_info.get("url", "")
                        if url_val:
                            # Truncate base64 strings to keep history sane
                            trunc_url = url_val[:30] + "..." if len(url_val) > 40 else url_val
                            text_parts.append(f"[Image provided via UI: {trunc_url}]")
        return "\n".join(text_parts).strip()
    return ""


def _load_feishu_chat_records() -> list[dict]:
    if not FEISHU_CHATS_FILE.exists():
        return []
    try:
        data = json.loads(FEISHU_CHATS_FILE.read_text("utf-8"))
        return data if isinstance(data, list) else []
    except (Exception, BaseException) as e:
        if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
        logger.warning("Failed to read Feishu chat records: %s", e)
        return []


def _queue_feishu_notification(title: str, content: str) -> str:
    # Delegate to the unified NotificationManager to avoid dual-writer race
    # on FEISHU_NOTIFY_QUEUE_FILE.  The FeishuChannel inside the manager
    # handles locking and atomic writes.
    notif = _notification_manager.notify(
        title=title,
        body=content,
        source="feishu_legacy",
        channels=["feishu"],  # only feishu, not desktop/webhook
    )
    return notif.id


async def _run_scheduled_prompt(schedule: "UserSchedule"):
    """
    Executes a scheduled user prompt inside the bound conversational cascade (session).
    This function spawns a headless agent run and the model's memory manager saves the results.
    """
    prompt = build_schedule_execution_prompt(schedule)
    logger.info(
        "[Scheduled Loop] Triggering schedule '%s' (source=%s, category=%s, cascade=%s)",
        schedule.title,
        schedule.source,
        schedule.category,
        schedule.cascade_id or "<ephemeral>",
    )

    runner = StreamingAgentRunner(
        model=_default_model_id(),
        cascade_id=schedule.cascade_id or "",
        agent_id="loop_worker",
        is_background=True,
    )

    try:
        await asyncio.wait_for(
            _consume_schedule_runner(runner, prompt),
            timeout=_scheduled_task_timeout_seconds(),
        )
        runner_task = getattr(runner, "_task", None)
        completed_cleanly = bool(getattr(runner, "_done", False))
        if not completed_cleanly or (runner_task and not runner_task.done()):
            await _cancel_schedule_runner(runner)
            logger.error(
                "[Scheduled Loop] Runner exited before completion: %s (done=%s, task_done=%s)",
                schedule.title,
                completed_cleanly,
                runner_task.done() if runner_task else None,
            )
            return "Scheduled task stream exited before completion"
        return f"Execution completed in cascade {(runner.cascade_id or '')[:8]}"
    except asyncio.TimeoutError:
        await _cancel_schedule_runner(runner)
        timeout_s = _scheduled_task_timeout_seconds()
        logger.error("[Scheduled Loop] Timed out after %.2fs: %s", timeout_s, schedule.title)
        return f"Scheduled task timed out after {timeout_s}s"
    except Exception as e:
        logger.error(f"[Scheduled Loop] Error executing loop prompt: {e}")
        return str(e)


async def _consume_schedule_runner(runner: StreamingAgentRunner, prompt: str) -> None:
    if hasattr(runner, "run_headless"):
        await runner.run_headless(prompt)
        return

    # Backward-compatible fallback for test doubles or older runner variants.
    async for _ in runner.run_and_stream(prompt):
        pass


async def _cancel_schedule_runner(runner: StreamingAgentRunner) -> None:
    task = getattr(runner, "_task", None)
    if task and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _scheduled_task_timeout_seconds() -> float:
    raw = str(os.environ.get("CORTEX_SCHEDULE_TASK_TIMEOUT_SECONDS", "120")).strip()
    try:
        timeout_s = float(raw)
    except ValueError:
        return 120.0
    return max(timeout_s, 0.01)


def _make_utility_llm_client(model_id: str | None = None) -> tuple[LLMClient, str]:
    selected_model = model_id or _default_model_id()
    model_cfg = _resolve_model_selection(selected_model)
    raw_model = model_cfg["raw_model"] or selected_model
    client = LLMClient(
        api_key=model_cfg["api_key"] or DEFAULT_API_KEY,
        api_base=model_cfg["api_base"] or DEFAULT_API_BASE,
        default_model=raw_model,
        timeout=120,
    )
    return client, raw_model


async def _run_proactive_planner(schedule: "UserSchedule"):
    scheduler = getattr(app.state, "scheduler", None)
    store = getattr(getattr(scheduler, "state", None), "store", None)
    memory_manager = getattr(app.state, "memory_manager", None)
    session_manager = get_session_manager(checkpoint_dir=str(CORTEX_DIR / "checkpoints"))
    llm_client, model = _make_utility_llm_client()
    result = await run_proactive_planner(
        store,
        memory_manager,
        session_manager,
        llm_client=llm_client,
        model=model,
    )
    return result


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    if not MODEL_OPTIONS:
        return JSONResponse({"error": "no models configured"}, status_code=503)
    messages = body.get("messages", [])
    cascade_id = body.get("cascade_id") or uuid.uuid4().hex[:16]
    explicit_prompt_append = str(body.get("system_prompt_append") or "").strip()
    agent_id = str(body.get("agent_id") or "").strip()
    workdir = str(body.get("workdir") or "").strip()
    model, bound_profile = _resolve_runner_model(body.get("model"), agent_id=agent_id)
    system_parts = [
        text for text in (_coerce_message_text(m.get("content", "")) for m in messages if m.get("role") == "system")
        if text
    ]

    # Extract the last user message (text + images + audio for multimodal)
    user_msg = ""
    user_images: list[dict] | None = None
    user_audio: dict | None = None  # {base64, mime, duration}
    for m in reversed(messages):
        if m.get("role") == "user":
            content = m.get("content", "")
            if isinstance(content, list):
                # Multipart content — extract text, image_url, and audio parts
                text_parts = [p.get("text", "") for p in content if p.get("type") == "text"]
                user_msg = " ".join(text_parts)
                raw_images = []
                for p in content:
                    if p.get("type") == "image_url":
                        url = (p.get("image_url") or {}).get("url", "")
                        if url.startswith("data:") and ";base64," in url:
                            header, b64data = url.split(";base64,", 1)
                            mime = header[len("data:"):]
                            raw_images.append({"base64": b64data, "mime": mime})
                    elif p.get("type") == "audio":
                        audio_url = (p.get("audio") or {}).get("url", "")
                        audio_duration = (p.get("audio") or {}).get("duration", 0)
                        if audio_url.startswith("data:") and ";base64," in audio_url:
                            header, b64data = audio_url.split(";base64,", 1)
                            mime = header[len("data:"):]
                            user_audio = {"base64": b64data, "mime": mime, "duration": audio_duration}
                if raw_images:
                    user_images = raw_images
            else:
                user_msg = content
            break

    # Debug: log what was extracted from the last user message
    logger.info("[Voice Debug] user_msg=%r (len=%d), has_audio=%s, has_images=%s",
                (user_msg[:60] if user_msg else ""), len(user_msg) if isinstance(user_msg, str) else 0,
                user_audio is not None, user_images is not None)

    # ── ASR: transcribe audio to text via SiliconFlow ──
    if user_audio:
        try:
            transcribed = await _transcribe_audio_asr(user_audio)
            if transcribed:
                user_msg = transcribed
                logger.info("ASR transcription: %s", transcribed[:80])
            else:
                user_msg = user_msg or "(语音消息转写失败)"
        except Exception as e:
            logger.error("ASR transcription failed: %s", e)
            user_msg = user_msg or "(语音消息转写失败)"

    if not user_msg and not user_images:
        return JSONResponse({"error": "No user message found"}, status_code=400)

    if not user_msg and user_images:
        user_msg = "请分析这张图片"

    # Save uploaded images to disk so the agent can reference them by path
    if user_images:
        user_images, saved_paths = _save_uploaded_images(user_images)
        if saved_paths:
            paths_note = "\n".join(f"- `{p}`" for p in saved_paths)
            user_msg = (
                f"{user_msg}\n\n"
                f"[_系统注：用户上传了图片。作为多模态模型，你已能直接看清内容，优先使用原生视觉分析。除非用户明确要求用代码编辑/裁剪图片，否则绝不要对以下本地路径使用 OCR/读取工具：\n{paths_note}]"
            )

    # ── Custom Slash Command Interceptor ──
    if user_msg.startswith("/loop "):
        try:
            loop_cmd = user_msg[6:].strip()
            parts = loop_cmd.split(maxsplit=1)
            if len(parts) == 2:
                duration_str, remainder = parts
                
                remainder_parts = remainder.split(maxsplit=1)
                max_runs = 10
                loop_prompt = remainder
                if len(remainder_parts) == 2 and remainder_parts[0].isdigit():
                    max_runs = int(remainder_parts[0])
                    loop_prompt = remainder_parts[1]
                
                mult = 1
                clean_dur = duration_str
                if clean_dur.endswith('s'):
                    mult = 1; clean_dur = clean_dur[:-1]
                elif clean_dur.endswith('m'):
                    mult = 60; clean_dur = clean_dur[:-1]
                elif clean_dur.endswith('h'):
                    mult = 3600; clean_dur = clean_dur[:-1]
                
                interval_s = float(clean_dur) * mult
                from cortex.scheduler.state import UserSchedule
                from cortex.scheduler.schedule import compute_next_run_at
                
                sched = getattr(request.app.state, "scheduler", None)
                if sched and sched.state.store:
                    new_sch = UserSchedule(
                        id=uuid.uuid4().hex[:12],
                        title=f"[Loop] {duration_str}x{max_runs}",
                        prompt=loop_prompt,
                        schedule_kind="every",
                        interval_s=interval_s,
                        cascade_id=cascade_id,
                        max_runs=max_runs,
                        total_runs=0,
                    )
                    new_sch.next_run_at = compute_next_run_at(new_sch)
                    await sched.state.store.asave_schedule(new_sch)
                    
                    async def mock_loop_stream():
                        msg = f"✅ 已创建后台循环任务：设定每 **{duration_str}** 执行一次，最多执行 **{max_runs}** 次后自动过期。\n\n> {loop_prompt}\n\n_（如需提前中止，请发送 `/stoploop` 指令）_"
                        payload = {"cascade_id": cascade_id, "choices": [{"delta": {"content": msg}}]}
                        yield f"data: {json.dumps(payload)}\n\n"
                        yield "data: [DONE]\n\n"
                    return StreamingResponse(
                        mock_loop_stream(),
                        media_type="text/event-stream",
                        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"}
                    )
        except Exception as e:
            logger.warning(f"Failed to parse /loop command: {e}")

    elif user_msg.strip() == "/stoploop":
        sched = getattr(request.app.state, "scheduler", None)
        stopped = 0
        if sched and sched.state.store:
            all_sch = await sched.state.store.alist_schedules()
            for s in all_sch:
                if s.cascade_id == cascade_id and s.title.startswith("[Loop]"):
                    await sched.state.store.adelete_schedule(s.id)
                    stopped += 1
        
        async def mock_stop_stream():
            msg = f"✅ 已为您中止当前会话中的 **{stopped}** 个后台调度任务。" if stopped else "⚠️ 当前会话暂无正在运行的后台循环任务。"
            payload = {"cascade_id": cascade_id, "choices": [{"delta": {"content": msg}}]}
            yield f"data: {json.dumps(payload)}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(
            mock_stop_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"}
        )

    request_prompt_append = "\n\n".join(
        part for part in [explicit_prompt_append, *system_parts] if part
    )
    
    artifacts_mode = body.get("artifacts_mode", False)
    if artifacts_mode:
        # Determine the base directory for artifacts
        base_dir = workdir if workdir else str(Path.home() / "code")
        artifacts_dir = str(Path(base_dir) / "artifacts")
        # Ensure it exists using pathlib instead of relying on the agent
        Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
        artifacts_note = (
            f"\n\n[_系统注：Artifacts 模式已开启_]\n"
            f"请将你接下来编写或修改的所有**全新或长篇的代码文件、独立图文、项目配置等工作产物**存放并写入到专属目录 `{artifacts_dir}` 中。\n"
            f"你需要保持当前工程根目录的极度整洁！任何实质性修改必须在该 artifacts 目录下操作。"
        )
        request_prompt_append = request_prompt_append + artifacts_note

    allowed_tools = body.get("allowed_tools")
    skills = body.get("skills")
    # Extract conversation history (excluding the current user message)
    # to pass to the runner for session recovery after server restarts.
    history_msgs = [
        {"role": m.get("role"), "content": _coerce_message_text(m.get("content", ""))}
        for m in messages
        if m.get("role") in ("user", "assistant") and _coerce_message_text(m.get("content", ""))
    ]
    # The last user message is the current turn, handled by execute_async;
    # only pass prior turns as history.
    if history_msgs and history_msgs[-1]["role"] == "user":
        history_msgs = history_msgs[:-1]

    # Truncate history scale using system configuration limit
    from cortex.config import CascadeConfig
    max_history_len = CascadeConfig().prompt.max_history_messages
    if max_history_len > 0 and history_msgs and len(history_msgs) > max_history_len:
        history_msgs = history_msgs[-max_history_len:]

    chat_mode = _normalize_chat_mode(body.get("mode"))

    runner = StreamingAgentRunner(
        model=model,
        cascade_id=cascade_id,
        system_prompt_append=request_prompt_append,
        agent_id=agent_id,
        allowed_tools=list(allowed_tools) if isinstance(allowed_tools, list) else None,
        skills=list(skills) if isinstance(skills, list) else None,
        history_messages=history_msgs if history_msgs else None,
        mode=chat_mode,
        public_base_url=_infer_public_base_url(request),
        workdir=workdir,
    )
    if bound_profile:
        runner._cached_profile = bound_profile
        runner._cached_profile_agent_id = agent_id

    return StreamingResponse(
        runner.run_and_stream(user_msg, images=user_images),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )




# ── Config (rules) ──

@app.get("/v1/config")
async def get_config():
    data = _load_global_config()
    return data


@app.post("/v1/config")
async def save_config(request: Request):
    body = await request.json()
    _save_global_config(body)
    return {"ok": True}


# Alias: frontend may call /v1/rules instead of /v1/config
@app.post("/v1/rules")
async def save_rules(request: Request):
    body = await request.json()
    _save_global_config(body)
    return {"ok": True}




# ── Notifications ──


# ── Arenas / Multi-agent ──

# ── Directory browsing (for workdir picker) ──

@app.get("/v1/browse-dir")
async def browse_directory(request: Request):
    """Browse server directories for the workdir picker UI."""
    path = request.query_params.get("path", "").strip()
    if not path:
        path = str(Path.home() / "code")
    target = Path(path).expanduser().resolve()
    if not target.exists() or not target.is_dir():
        # Fall back to home
        target = Path.home()
    dirs = []
    try:
        for entry in sorted(target.iterdir()):
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                dirs.append({"name": entry.name, "path": str(entry)})
    except PermissionError:
        pass
    parent = str(target.parent) if target != target.parent else None
    return {
        "current": str(target),
        "parent": parent,
        "dirs": dirs,
    }


@app.post("/v1/create-dir")
async def create_directory(request: Request):
    """Create a new directory."""
    import fastapi
    try:
        data = await request.json()
        parent = data.get("parent", "").strip()
        name = data.get("name", "").strip()
        if not parent or not name:
            raise fastapi.HTTPException(status_code=400, detail="Missing parent or name")
        target = Path(parent).expanduser().resolve() / name
        target.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "path": str(target)}
    except fastapi.HTTPException:
        raise
    except Exception as e:
        raise fastapi.HTTPException(status_code=500, detail=str(e))


@app.get("/v1/tools")
async def list_available_tools():
    """Return all registered tool names, grouped by category, for frontend UI."""
    reg = ToolRegistry()
    register_default_tools(reg)
    # Group tools by category for better UI
    tool_groups = {
        "文件操作": ["view_file", "write_to_file", "list_directory", "find",
                    "replace_file_content", "view_file_outline", "view_content_chunk", "related_files"],
        "搜索": ["grep_search", "search_web", "find_all_references"],
        "终端": ["run_command", "command_status", "read_terminal"],
        "Agent 核心": ["ask_user_question", "finish", "update_plan", "deep_think", "inform", "suggestions"],
        "代码分析": ["view_code_item", "compile", "report_bugs", "git_commit", "lint_diff"],
        "测试部署": ["do_testing", "deploy_web_app", "check_deploy_status"],
        "记忆": ["core_memory_append", "core_memory_replace",
                 "memory_save", "memory_search", "memory_get", "memory_list", "memory_delete", "memory_import"],
        "工具": ["read_url_content", "clipboard", "read_notebook", "edit_notebook", "create_recipe", "proxy_web_server"],
        "多 Agent": [
            "task_subagent",
            "get_subagent_result",
            "parallel_subagents",
            "team_create",
            "send_message",
            "await_message",
        ],
        "日程": ["manage_schedule"],
        "工作项": ["create_work_item", "update_work_item", "list_work_items"],
    }
    all_names = set(reg.list_tool_names())
    return {
        "tools": sorted(all_names),
        "groups": {k: [t for t in v if t in all_names] for k, v in tool_groups.items()},
    }


# ── Prompt cards (persisted to JSON file) ──

_PROMPT_CARDS_FILE = os.path.join(CORTEX_DIR, "prompt_cards.json")

def _load_prompt_cards() -> list:
    try:
        with open(_PROMPT_CARDS_FILE, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []

def _save_prompt_cards(cards: list):
    with open(_PROMPT_CARDS_FILE, "w") as f:
        json.dump(cards, f, ensure_ascii=False, indent=2)

@app.get("/api/prompt-cards")
async def get_prompt_cards():
    return _load_prompt_cards()


@app.post("/api/prompt-cards")
async def save_prompt_card(request: Request):
    body = await request.json()
    cards = _load_prompt_cards()
    import uuid
    card = {
        "id": str(uuid.uuid4())[:8],
        "icon": body.get("icon", "📌"),
        "title": body.get("title", ""),
        "prompt": body.get("prompt", ""),
    }
    cards.append(card)
    _save_prompt_cards(cards)
    return {"ok": True, "cards": cards}


@app.delete("/api/prompt-cards")
async def delete_prompt_card(request: Request):
    body = await request.json()
    card_id = body.get("id", "")
    cards = _load_prompt_cards()
    cards = [c for c in cards if c.get("id") != card_id]
    _save_prompt_cards(cards)
    return {"ok": True, "cards": cards}


# ── Feishu (stub) ──

@app.get("/api/feishu-chats")
async def feishu_chats():
    return _load_feishu_chat_records()


@app.post("/api/feishu/notify")
async def feishu_notify(request: Request):
    body = await request.json()
    title = str(body.get("title") or "").strip()
    content = str(body.get("content") or "").strip()
    if not title:
        return JSONResponse({"error": "title required"}, status_code=400)
    if not content:
        return JSONResponse({"error": "content required"}, status_code=400)
    item_id = _queue_feishu_notification(title, content)
    return {"ok": True, "queued": True, "id": item_id}



# ── App Configuration Endpoint (公网配置下发，免认证) ──

APP_CONFIG_FILE = CORTEX_DIR / "app_config.json"

def _load_app_config() -> dict:
    """Load app configuration for mobile clients."""
    defaults = {
        "min_version": "1.0.0",
        "latest_version": "1.0.0",
        "update_url": "",
        "announcement": "",
        # Mobile / app clients; must be set by deployers (see .env.example: CORTEX_PUBLIC_BASE_URL).
        "server_url": os.environ.get("CORTEX_PUBLIC_BASE_URL", "").strip().rstrip("/"),
        "features": {
            "tts_enabled": True,
            "arena_enabled": True,
            "schedule_enabled": True,
        },
    }
    if APP_CONFIG_FILE.exists():
        try:
            saved = json.loads(APP_CONFIG_FILE.read_text("utf-8"))
            defaults.update(saved)
        except (OSError, json.JSONDecodeError):
            pass
    return defaults


@app.get("/v1/app/config", tags=["config"])
async def get_app_config():
    """返回 App 客户端配置（免认证）。

    移动端可定期调用此接口获取：
    - 最新版本号 / 最低版本号（用于强制更新检查）
    - 更新下载地址
    - 公告信息
    - 功能开关
    """
    return _load_app_config()


@app.put("/v1/app/config", tags=["config"])
async def update_app_config(request: Request):
    """更新 App 客户端配置。"""
    body = await request.json()
    config = _load_app_config()
    config.update(body)
    CORTEX_DIR.mkdir(parents=True, exist_ok=True)
    APP_CONFIG_FILE.write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return config


# ── Static files (webui) ──

webui_dir = BASE_DIR / "webui"
if webui_dir.is_dir():
    app.mount("/webui", StaticFiles(directory=str(webui_dir)), name="webui")


@app.get("/", response_class=HTMLResponse)
async def root():
    index_path = webui_dir / "index.html"
    if index_path.exists():
        return HTMLResponse(index_path.read_text("utf-8"))
    return HTMLResponse("<h1>Mimosa</h1><p>WebUI not found. Place files in ./webui/</p>")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Entry point
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━



if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    token_display = AUTH_TOKEN[:8] + "…" + AUTH_TOKEN[-4:] if len(AUTH_TOKEN) > 16 else AUTH_TOKEN
    print(f"╔══════════════════════════════════════════════════╗")
    print(
        "║"
        + " " * 5
        + "Mimosa Server v"
        + _MIMOSA_VERSION
        + " " * (30 - len(_MIMOSA_VERSION))
        + "║"
    )
    print(f"║     http://localhost:{port}                       ║")
    print(f"║     Models: {len(MODEL_OPTIONS)} configured                      ║")
    print(f"║     Auth token: {token_display:<33}║")
    print(f"║     Token file: .cortex/auth_token               ║")
    print(f"╚══════════════════════════════════════════════════╝")
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
