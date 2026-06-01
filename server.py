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
from cortex.config.settings import CascadeConfig
from cortex.config.constants import SSEEvent
from cortex.core.engine import CascadeExecutor
from cortex.core.registration import register_default_tools, register_mcp_tools
from cortex.llm.client import LLMClient
from cortex.extensions.mcp_manager import MCPManager
from cortex.memory.runtime import build_memory_manager
from cortex.state.session import get_session_manager, CascadeRunState
from cortex.tools.registry import ToolRegistry
from cortex.streaming.runner import (
    StreamingAgentRunner,
    _format_sse_event,
    _normalize_chat_mode,
    _sse_event,
)
from cortex.streaming.deps import RunnerDeps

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
TASKS_DIR = CORTEX_DIR / "tasks"
FEISHU_DIR = BASE_DIR / "feishu"
FEISHU_DATA_DIR = FEISHU_DIR / "data"
FEISHU_CHATS_FILE = FEISHU_DATA_DIR / "feishu_chats.json"
WECHAT_DIR = BASE_DIR / "wechat"
WECHAT_DATA_DIR = WECHAT_DIR / "data"
WECHAT_NOTIFY_QUEUE_FILE = WECHAT_DATA_DIR / "notify_queue.json"
AUTH_TOKEN_FILE = CORTEX_DIR / "auth_token"

# Load .env file
load_dotenv(BASE_DIR / ".env")


# ── Auth token management (cortex.integrations.auth) ──
from cortex.integrations.auth import load_or_create_auth_token, BearerTokenMiddleware

AUTH_TOKEN: str = load_or_create_auth_token(CORTEX_DIR)

# ── Provider discovery (cortex.extensions.providers) ──
from cortex.extensions.providers import init_providers, resolve_model_selection as _resolve_model_impl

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
from cortex.state.db import CortexDB, get_db as _get_cortex_db
_cortex_db = CortexDB(str(CORTEX_DIR / "cortex.db"))

# ── Notification Manager ──
from cortex.integrations.notify import (
    DesktopChannel,
    
    Notification,
    NotificationManager,
    WeChatChannel,
    WebhookChannel,
)

_notification_manager = NotificationManager(db=_cortex_db)
_notification_manager.register(DesktopChannel())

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


def build_runner_deps() -> RunnerDeps:
    """Construct runner dependencies from server globals."""
    return RunnerDeps(
        global_rules=_global_rules,
        default_api_key=DEFAULT_API_KEY,
        default_api_base=DEFAULT_API_BASE,
        cortex_dir=CORTEX_DIR,
        mcp_manager=_mcp_manager,
        notification_manager=_notification_manager,
        provider_cfg_map=_provider_cfg_map,
        resolve_model_selection=_resolve_model_selection,
        get_agent_profile=_get_agent_profile,
        get_session_manager=get_session_manager,
    )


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

    # Fire and forget recovery for abruptly interrupted sessions
    try:
        from cortex.state.session import get_session_manager
        from cortex.utils.recovery import AutoRecoveryManager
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
        _connect_task = asyncio.create_task(_mcp_manager.connect_all_async())
        await _connect_task
    except (Exception, BaseException) as e:
        logger.error(f"MCP startup connection failed (non-fatal): {e}")

    # ── Global Memory Manager (for REST API) ──
    try:
        _mem_config = CascadeConfig()
        _mem_config.workspace_paths = [str(Path.home())]
        _mem_config.memory_file = str(CORTEX_DIR / "memories")
        _mem_config.core_memory_file = str(CORTEX_DIR / "core_memory.json")
        app.state.memory_manager = build_memory_manager(_mem_config)
        logger.warning("Global MemoryManager initialized")
    except (OSError, ImportError, ValueError) as e:
        logger.error(f"MemoryManager init failed (non-fatal): {e}")
        app.state.memory_manager = None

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
        {"name": "config", "description": "系统配置"},
    ],
    lifespan=lifespan,
)


# ── Auth middleware ──


# BearerTokenMiddleware from cortex.integrations.auth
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
# ── Chat (re-export for tests) ──
from routes.chat import coerce_message_text as _coerce_message_text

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
from routes.chats import router as _chats_router
from routes.app import router as _app_router
from routes.wechat_login import router as _wechat_login_router
from routes.chat import router as _chat_router
from routes.health import router as _health_router
from routes.files import router as _files_router
from routes.models_api import router as _models_router
from routes.global_config import router as _global_config_router
from routes.prompt_cards import router as _prompt_cards_router
from routes.feishu import router as _feishu_router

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
app.include_router(_chats_router)
app.include_router(_app_router)
app.include_router(_wechat_login_router)
app.include_router(_chat_router)
app.include_router(_health_router)
app.include_router(_files_router)
app.include_router(_models_router)
app.include_router(_global_config_router)
app.include_router(_prompt_cards_router)
app.include_router(_feishu_router)

if os.environ.get("MIMOSA_ENABLE_DEBUG_ROUTES", "").strip().lower() in ("1", "true", "yes", "on"):
    from routes.debug import router as _debug_router

    app.include_router(_debug_router)



# ── Notifications ──


# ── Arenas / Multi-agent ──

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
