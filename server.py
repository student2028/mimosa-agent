#!/usr/bin/env python3
"""
Mimosa — FastAPI backend server.

Bridges the Mimosa WebUI/App frontend with the CascadeExecutor engine.
Provides REST + SSE streaming endpoints matching the frontend's API contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from cortex import __version__ as _MIMOSA_VERSION
from cortex.config.settings import CascadeConfig
from cortex.integrations.auth import BearerTokenMiddleware
from cortex.memory.runtime import build_memory_manager
from cortex.state.session import get_session_manager
from cortex.streaming.runner import (
    StreamingAgentRunner,
    _format_sse_event,
    _normalize_chat_mode,
    _sse_event,
)
from cortex.utils.recovery import AutoRecoveryManager
from host.app_state import MimosaState, bootstrap_mimosa_state
from host.request_url import infer_public_base_url, normalize_public_base_url

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Application state (paths, providers, MCP, notifications)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

BASE_DIR = Path(__file__).parent
mimosa: MimosaState = bootstrap_mimosa_state(BASE_DIR)

# Backward-compatible module-level aliases (tests and legacy imports)
CORTEX_DIR = mimosa.cortex_dir
SKILLS_DIR = mimosa.skills_dir
CONFIG_FILE = mimosa.config_file
AGENT_PROFILES_FILE = mimosa.agent_profiles_file
TASKS_DIR = mimosa.paths.tasks_dir
FEISHU_DIR = mimosa.paths.feishu_dir
FEISHU_DATA_DIR = mimosa.paths.feishu_data_dir
FEISHU_CHATS_FILE = mimosa.feishu_chats_file
WECHAT_DIR = mimosa.paths.wechat_dir
WECHAT_DATA_DIR = mimosa.paths.wechat_data_dir
WECHAT_NOTIFY_QUEUE_FILE = mimosa.paths.wechat_notify_queue_file
AUTH_TOKEN_FILE = mimosa.paths.auth_token_file
AUTH_TOKEN = mimosa.auth_token
MODEL_OPTIONS = mimosa.model_options
DEFAULT_API_BASE = mimosa.default_api_base
DEFAULT_API_KEY = mimosa.default_api_key
_provider_cfgs = mimosa.provider_cfgs
_provider_cfg_map = mimosa.provider_cfg_map
_active_provider_cfg = mimosa.active_provider_cfg
_mcp_manager = mimosa.mcp_manager
_server_start_time = mimosa.server_start_time
_cortex_db = mimosa.cortex_db
_notification_manager = mimosa.notification_manager
WEBHOOK_HISTORY_FILE = mimosa.webhook_history_file
_webhook_history_lock = mimosa.webhook_history_lock
_webhook_semaphore = mimosa.webhook_semaphore
_global_rules = mimosa.global_rules


def _resolve_model_selection(model_id: str | None) -> dict[str, Any]:
    return mimosa.resolve_model_selection(model_id)


def _load_global_config() -> dict:
    return mimosa.load_global_config()


def _save_global_config(data: dict) -> None:
    mimosa.save_global_config(data)
    global _global_rules
    _global_rules = mimosa.global_rules


def _normalize_agent_profile(item: Any) -> dict[str, Any] | None:
    return mimosa.normalize_agent_profile(item)


def _load_agent_profiles() -> list[dict[str, Any]]:
    return mimosa.load_agent_profiles()


def _save_agent_profiles(profiles: list[dict[str, Any]]) -> None:
    mimosa.save_agent_profiles(profiles)


def _get_agent_profile(agent_id: str) -> dict[str, Any] | None:
    return mimosa.get_agent_profile(agent_id)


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
    return mimosa.agent_profile_summary(profile)


def build_runner_deps():
    from cortex.streaming.deps import RunnerDeps
    from cortex.state.session import get_session_manager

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
    from host.request_url import trust_forwarded_origin

    return trust_forwarded_origin()


def _normalize_public_base_url(raw: str) -> str:
    return normalize_public_base_url(raw)


def _infer_public_base_url(request: Request) -> str:
    return infer_public_base_url(request)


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
    raw = (os.environ.get("CORTEX_PHASE6_PORT") or "").strip()
    if raw:
        return [int(x.strip()) for x in raw.split(",") if x.strip()]
    return [9333, 19333]


async def _start_phase6_signal_server() -> tuple[asyncio.AbstractServer, int] | None:
    def _make_handler(listen_port: int):
        async def _handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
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
    from cortex.core.scheduler import scheduler_loop
    cleanup_task = asyncio.create_task(_session_cleanup_loop())
    scheduler_task = asyncio.create_task(scheduler_loop())

    try:
        asyncio.create_task(
            AutoRecoveryManager.start_auto_recovery(
                session_manager=get_session_manager(),
                base_runner_cls=StreamingAgentRunner,
                notification_manager=_notification_manager,
                hours_limit=2.0,
            )
        )
    except Exception as e:
        logger.error("Auto recovery dispatch failed: %s", e)

    try:
        _connect_task = asyncio.create_task(_mcp_manager.connect_all_async())
        await _connect_task
    except (Exception, BaseException) as e:
        logger.error("MCP startup connection failed (non-fatal): %s", e)

    try:
        mem_config = CascadeConfig()
        mem_config.workspace_paths = [str(Path.home())]
        mem_config.memory_file = str(CORTEX_DIR / "memories")
        mem_config.core_memory_file = str(CORTEX_DIR / "core_memory.json")
        app.state.memory_manager = build_memory_manager(mem_config)
        logger.warning("Global MemoryManager initialized")
    except (OSError, ImportError, ValueError) as e:
        logger.error("MemoryManager init failed (non-fatal): %s", e)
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
        scheduler_task.cancel()
        try:
            await _mcp_manager.disconnect_all_async()
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            logger.debug("MCP shutdown cleanup note: %s", e)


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
app.state.mimosa = mimosa

app.add_middleware(BearerTokenMiddleware, token=AUTH_TOKEN)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*", "Authorization"],
    expose_headers=["*", "X-Request-ID", "X-Response-Time"],
)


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

for _router in (
    _auth_router,
    _memories_router,
    _skills_router,
    _notify_router,
    _agent_profiles_router,
    _webhook_router,
    _mcp_router,
    _tts_router,
    _cascade_router,
    _schedules_router,
    _chats_router,
    _app_router,
    _wechat_login_router,
    _chat_router,
    _health_router,
    _files_router,
    _models_router,
    _global_config_router,
    _prompt_cards_router,
    _feishu_router,
):
    app.include_router(_router)

if os.environ.get("MIMOSA_ENABLE_DEBUG_ROUTES", "").strip().lower() in ("1", "true", "yes", "on"):
    from routes.debug import router as _debug_router

    app.include_router(_debug_router)

webui_dir = BASE_DIR / "webui"
if webui_dir.is_dir():
    app.mount("/webui", StaticFiles(directory=str(webui_dir)), name="webui")


@app.get("/", response_class=HTMLResponse)
async def root():
    index_path = webui_dir / "index.html"
    if index_path.exists():
        return HTMLResponse(index_path.read_text("utf-8"))
    return HTMLResponse("<h1>Mimosa</h1><p>WebUI not found. Place files in ./webui/</p>")


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", 8000))
    token_display = AUTH_TOKEN[:8] + "…" + AUTH_TOKEN[-4:] if len(AUTH_TOKEN) > 16 else AUTH_TOKEN
    print("╔══════════════════════════════════════════════════╗")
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
    print("║     Token file: .cortex/auth_token               ║")
    print("╚══════════════════════════════════════════════════╝")
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
