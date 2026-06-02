"""Central application state for the Mimosa FastAPI host."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv

from cortex import __version__ as MIMOSA_VERSION
from cortex.extensions.mcp_manager import MCPManager
from cortex.extensions.providers import init_providers, resolve_model_selection
from cortex.integrations.auth import load_or_create_auth_token
from cortex.integrations.notify import (
    DesktopChannel,
    NotificationManager,
    WeChatChannel,
    WebhookChannel,
)
from cortex.state.db import CortexDB, get_db
from cortex.state.session import get_session_manager, init_session_manager
from cortex.streaming.deps import RunnerDeps

logger = logging.getLogger(__name__)

_singleton: MimosaState | None = None


@dataclass
class MimosaPaths:
    base_dir: Path
    cortex_dir: Path
    skills_dir: Path
    config_file: Path
    agent_profiles_file: Path
    tasks_dir: Path
    feishu_dir: Path
    feishu_data_dir: Path
    feishu_chats_file: Path
    wechat_dir: Path
    wechat_data_dir: Path
    wechat_notify_queue_file: Path
    auth_token_file: Path
    webhook_history_file: Path


@dataclass
class MimosaState:
    """Runtime services and configuration shared across route handlers."""

    paths: MimosaPaths
    version: str
    auth_token: str
    model_options: list[dict[str, Any]]
    default_api_key: str
    default_api_base: str
    provider_cfgs: list[dict[str, Any]]
    provider_cfg_map: dict[str, Any]
    active_provider_cfg: dict[str, Any]
    mcp_manager: MCPManager = field(repr=False)
    cortex_db: CortexDB = field(repr=False)
    notification_manager: NotificationManager = field(repr=False)
    global_rules: str = ""
    server_start_time: float = field(default_factory=time.time)
    webhook_history_lock: threading.Lock = field(default_factory=threading.Lock)
    webhook_semaphore: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(3)
    )

    # ── Paths (convenience aliases) ──

    @property
    def base_dir(self) -> Path:
        return self.paths.base_dir

    @property
    def cortex_dir(self) -> Path:
        return self.paths.cortex_dir

    @property
    def skills_dir(self) -> Path:
        return self.paths.skills_dir

    @property
    def config_file(self) -> Path:
        return self.paths.config_file

    @property
    def agent_profiles_file(self) -> Path:
        return self.paths.agent_profiles_file

    @property
    def feishu_chats_file(self) -> Path:
        return self.paths.feishu_chats_file

    @property
    def webhook_history_file(self) -> Path:
        return self.paths.webhook_history_file

    # ── Global config ──

    def load_global_config(self) -> dict[str, Any]:
        if self.config_file.exists():
            try:
                data = json.loads(self.config_file.read_text("utf-8"))
                self.global_rules = data.get("rules", "")
                return data
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        return {"rules": ""}

    def save_global_config(self, data: dict[str, Any]) -> None:
        self.cortex_dir.mkdir(parents=True, exist_ok=True)
        self.global_rules = data.get("rules", "")
        self.config_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # ── Providers ──

    def resolve_model_selection(self, model_id: str | None) -> dict[str, Any]:
        return resolve_model_selection(
            model_id,
            provider_cfg_map=self.provider_cfg_map,
            provider_cfgs=self.provider_cfgs,
            active_provider_cfg=self.active_provider_cfg,
            model_options=self.model_options,
        )

    def reload_providers(self) -> dict[str, Any]:
        load_dotenv(self.base_dir / ".env", override=True)
        (
            self.provider_cfgs,
            self.provider_cfg_map,
            self.active_provider_cfg,
            self.model_options,
            self.default_api_base,
            self.default_api_key,
        ) = init_providers()
        return {
            "status": "ok",
            "active_provider": self.active_provider_cfg.get("provider", ""),
            "providers": [cfg["provider"] for cfg in self.provider_cfgs],
            "model_count": len(self.model_options),
        }

    # ── Agent profiles ──

    _VALID_TOOL_SETS = frozenset(
        {"full", "only_command", "command_and_edits", "no_search", "unspecified"}
    )

    @classmethod
    def normalize_tool_set(cls, raw: Any) -> str:
        value = str(raw or "").strip().lower()
        if not value or value == "unspecified":
            return ""
        if value in cls._VALID_TOOL_SETS:
            return value
        return ""

    @staticmethod
    def normalize_agent_profile(item: Any) -> dict[str, Any] | None:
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
        tags = (
            [str(tag).strip() for tag in raw_tags if str(tag).strip()]
            if isinstance(raw_tags, list)
            else []
        )
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        raw_allowed_tools = item.get("allowed_tools")
        allowed_tools = (
            [str(t).strip() for t in raw_allowed_tools if str(t).strip()]
            if isinstance(raw_allowed_tools, list)
            else []
        )
        raw_skills = item.get("skills")
        skills = (
            [str(s).strip() for s in raw_skills if str(s).strip()]
            if isinstance(raw_skills, list)
            else []
        )
        tool_set = MimosaState.normalize_tool_set(item.get("tool_set"))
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
            "tool_set": tool_set,
            "allowed_tools": allowed_tools,
            "skills": skills,
            "metadata": dict(metadata),
            "created_at": float(created_at) if isinstance(created_at, (int, float)) else now,
            "updated_at": float(updated_at) if isinstance(updated_at, (int, float)) else now,
        }

    def load_agent_profiles(self) -> list[dict[str, Any]]:
        if not self.agent_profiles_file.exists():
            return []
        try:
            raw = json.loads(self.agent_profiles_file.read_text("utf-8"))
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            logger.warning("Failed to read agent profiles: %s", e)
            return []
        if not isinstance(raw, list):
            return []
        profiles: list[dict[str, Any]] = []
        for item in raw:
            normalized = self.normalize_agent_profile(item)
            if normalized:
                profiles.append(normalized)
        return profiles

    def save_agent_profiles(self, profiles: list[dict[str, Any]]) -> None:
        self.cortex_dir.mkdir(parents=True, exist_ok=True)
        self.agent_profiles_file.write_text(
            json.dumps(profiles, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get_agent_profile(self, agent_id: str) -> dict[str, Any] | None:
        for profile in self.load_agent_profiles():
            if profile["agent_id"] == agent_id:
                return profile
        return None

    def get_agent_profile_safe(self, agent_id: str) -> dict[str, Any] | None:
        agent_id = str(agent_id or "").strip()
        if not agent_id:
            return None
        try:
            return self.get_agent_profile(agent_id)
        except (OSError, json.JSONDecodeError, KeyError, ValueError) as e:
            logger.warning("Failed to load profile %r while resolving model: %s", agent_id, e)
            return None

    def is_known_model_selection(self, model_id: str) -> bool:
        selected = str(model_id or "").strip()
        if not selected:
            return False
        for item in self.model_options:
            if selected == str(item.get("id") or "").strip():
                return True
            if selected == str(item.get("raw_model") or "").strip():
                return True
        return False

    def resolve_runner_model(
        self,
        requested_model: Any,
        *,
        agent_id: str = "",
        bound_profile: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        requested = str(requested_model or "").strip()
        profile = bound_profile if bound_profile is not None else self.get_agent_profile_safe(agent_id)
        profile_model = str((profile or {}).get("model") or "").strip()

        if requested:
            return requested, profile

        if profile_model:
            if self.is_known_model_selection(profile_model):
                return profile_model, profile
            logger.warning(
                "Profile %r requested unknown/unavailable model %r; falling back to request/default model",
                agent_id,
                profile_model,
            )

        return (self.model_options[0]["id"] if self.model_options else ""), profile

    @staticmethod
    def agent_profile_summary(profile: dict[str, Any]) -> dict[str, Any]:
        return {
            "agent_id": profile["agent_id"],
            "name": profile["name"],
            "model": profile["model"],
            "role_prompt": profile["role_prompt"],
            "avatar": profile.get("avatar", ""),
            "tags": list(profile.get("tags") or []),
            "tool_set": profile.get("tool_set") or "",
            "allowed_tools": list(profile.get("allowed_tools") or []),
            "skills": list(profile.get("skills") or []),
            "metadata": dict(profile.get("metadata") or {}),
            "created_at": profile["created_at"],
            "updated_at": profile["updated_at"],
        }

    # ── Runner wiring ──

    def build_runner_deps(self) -> RunnerDeps:
        return RunnerDeps(
            global_rules=self.global_rules,
            default_api_key=self.default_api_key,
            default_api_base=self.default_api_base,
            cortex_dir=self.cortex_dir,
            mcp_manager=self.mcp_manager,
            notification_manager=self.notification_manager,
            provider_cfg_map=self.provider_cfg_map,
            resolve_model_selection=self.resolve_model_selection,
            get_agent_profile=self.get_agent_profile,
            get_session_manager=get_session_manager,
        )


def _build_paths(base_dir: Path) -> MimosaPaths:
    cortex_dir = base_dir / ".cortex"
    feishu_dir = base_dir / "feishu"
    wechat_dir = base_dir / "wechat"
    return MimosaPaths(
        base_dir=base_dir,
        cortex_dir=cortex_dir,
        skills_dir=cortex_dir / "skills",
        config_file=cortex_dir / "config.json",
        agent_profiles_file=cortex_dir / "agent_profiles.json",
        tasks_dir=cortex_dir / "tasks",
        feishu_dir=feishu_dir,
        feishu_data_dir=feishu_dir / "data",
        feishu_chats_file=feishu_dir / "data" / "feishu_chats.json",
        wechat_dir=wechat_dir,
        wechat_data_dir=wechat_dir / "data",
        wechat_notify_queue_file=wechat_dir / "data" / "notify_queue.json",
        auth_token_file=cortex_dir / "auth_token",
        webhook_history_file=cortex_dir / "webhook_history.json",
    )


def _init_notification_manager(
    state: MimosaState,
    *,
    wechat_notify_queue_file: Path,
    config_file: Path,
) -> None:
    nm = NotificationManager(db=state.cortex_db)
    nm.register(DesktopChannel())
    nm.register(WeChatChannel(queue_file=wechat_notify_queue_file))

    webhook_url = os.environ.get("NOTIFY_WEBHOOK_URL", "")
    webhook_headers: dict[str, str] = {}
    if not webhook_url:
        try:
            if config_file.exists():
                saved_cfg = json.loads(config_file.read_text("utf-8"))
                webhook_url = saved_cfg.get("notifications", {}).get("webhook_url", "")
                webhook_headers = saved_cfg.get("notifications", {}).get("webhook_headers", {})
                if webhook_url:
                    nm.register(WebhookChannel(url=webhook_url, headers=webhook_headers))
                    logger.info("Restored webhook notification channel from config.json")
        except (OSError, json.JSONDecodeError, KeyError):
            pass
    if not webhook_url:
        nm.register(WebhookChannel())
    elif os.environ.get("NOTIFY_WEBHOOK_URL"):
        nm.register(WebhookChannel(url=webhook_url))

    state.notification_manager = nm


def bootstrap_mimosa_state(base_dir: Path | None = None) -> MimosaState:
    """Initialize host application state (paths, auth, providers, MCP, notifications)."""
    global _singleton

    root = base_dir or Path(__file__).resolve().parent.parent
    load_dotenv(root / ".env")

    paths = _build_paths(root)
    auth_token = load_or_create_auth_token(paths.cortex_dir)

    (
        provider_cfgs,
        provider_cfg_map,
        active_provider_cfg,
        model_options,
        default_api_base,
        default_api_key,
    ) = init_providers()

    mcp_manager = MCPManager(config_dir=str(paths.cortex_dir))
    mcp_manager.load_config()

    cortex_db = get_db(str(paths.cortex_dir / "cortex.db"))
    init_session_manager(cortex_db, str(paths.cortex_dir / "checkpoints"))

    state = MimosaState(
        paths=paths,
        version=MIMOSA_VERSION,
        auth_token=auth_token,
        model_options=model_options,
        default_api_key=default_api_key,
        default_api_base=default_api_base,
        provider_cfgs=provider_cfgs,
        provider_cfg_map=provider_cfg_map,
        active_provider_cfg=active_provider_cfg,
        mcp_manager=mcp_manager,
        cortex_db=cortex_db,
        notification_manager=NotificationManager(db=cortex_db),
    )
    _init_notification_manager(
        state,
        wechat_notify_queue_file=paths.wechat_notify_queue_file,
        config_file=paths.config_file,
    )
    state.load_global_config()

    _singleton = state
    return state


def get_mimosa_state() -> MimosaState:
    if _singleton is None:
        raise RuntimeError("MimosaState not initialized; call bootstrap_mimosa_state() first")
    return _singleton


def set_mimosa_state(state: MimosaState) -> None:
    global _singleton
    _singleton = state
