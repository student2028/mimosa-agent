"""Mimosa provider discovery and model resolution.

Reads {PROVIDER}_API_KEY, {PROVIDER}_MODELS, {PROVIDER}_API_BASE, etc. from
environment variables to build a unified model catalogue.
"""

from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


def _provider_model_uid(provider: str, model_id: str) -> str:
    return f"{provider}_{model_id}"


def _discover_provider_names() -> list[str]:
    providers: list[str] = []
    active = str(os.environ.get("ACTIVE_PROVIDER") or "").strip().lower()
    if active:
        providers.append(active)
    suffixes = ("_MODELS", "_API_BASE", "_API_KEY", "_DEFAULT_MODEL")
    for key in os.environ:
        upper_key = key.upper()
        for suffix in suffixes:
            if not upper_key.endswith(suffix):
                continue
            provider = upper_key[: -len(suffix)].lower()
            if provider and provider not in {"llm"} and provider not in providers:
                providers.append(provider)
            break
    if not providers:
        providers.append("silicon")
    return providers


def _load_provider_config(provider: str) -> dict:
    prefix = provider.upper()
    api_base = os.environ.get(f"{prefix}_API_BASE", "")
    api_key = os.environ.get(f"{prefix}_API_KEY", "")
    models_str = os.environ.get(f"{prefix}_MODELS", "")
    default_model = os.environ.get(f"{prefix}_DEFAULT_MODEL", "")
    if provider == "silicon":
        api_base = api_base or "https://api.siliconflow.cn/v1/"
    models = [m.strip() for m in models_str.split(",") if m.strip()] if models_str else []
    if not default_model and models:
        default_model = models[0]
    return {
        "provider": provider,
        "api_base": api_base,
        "api_key": api_key,
        "models": models,
        "default_model": default_model,
    }


def _load_provider_configs() -> list[dict[str, Any]]:
    configs: list[dict[str, Any]] = []
    for provider in _discover_provider_names():
        disabled = os.environ.get(f"{provider.upper()}_DISABLED", "").strip().lower()
        if disabled in ("true", "1", "yes"):
            logger.info("Provider %s is disabled, skipping", provider)
            continue
        cfg = _load_provider_config(provider)
        if cfg["models"]:
            configs.append(cfg)
    return configs


def init_providers() -> tuple[
    list[dict[str, Any]],  # provider_cfgs
    dict[str, dict],       # provider_cfg_map
    dict[str, Any],        # active_provider_cfg
    list[dict[str, Any]],  # MODEL_OPTIONS
    str,                   # DEFAULT_API_BASE
    str,                   # DEFAULT_API_KEY
]:
    """Initialize all provider configs and build the model catalogue.

    Returns a tuple of (provider_cfgs, provider_cfg_map, active_provider_cfg,
    MODEL_OPTIONS, DEFAULT_API_BASE, DEFAULT_API_KEY).
    """
    provider_cfgs = _load_provider_configs()
    provider_cfg_map = {cfg["provider"]: cfg for cfg in provider_cfgs}
    active_name = str(os.environ.get("ACTIVE_PROVIDER", "silicon") or "silicon").strip().lower()
    active_cfg = provider_cfg_map.get(active_name) or (provider_cfgs[0] if provider_cfgs else {
        "provider": active_name,
        "api_base": "",
        "api_key": "",
        "models": [],
        "default_model": "",
    })

    default_api_base = active_cfg["api_base"]
    default_api_key = active_cfg["api_key"]

    model_options: list[dict[str, Any]] = []
    for cfg in provider_cfgs:
        provider = cfg["provider"]
        default_model = str(cfg.get("default_model") or "")
        for idx, raw_model in enumerate(cfg.get("models") or []):
            uid = _provider_model_uid(provider, raw_model)
            model_options.append(
                {
                    "id": uid,
                    "model_uid": uid,
                    "label": uid,
                    "name": raw_model,
                    "raw_model": raw_model,
                    "provider": provider,
                    "family": raw_model,
                    "is_recommended": provider == active_cfg["provider"] and (
                        (default_model and raw_model == default_model) or (not default_model and idx == 0)
                    ),
                    "credit_multiplier": 1,
                }
            )

    logger.warning(
        "Providers: %s | Active: %s | Models: %s",
        [cfg["provider"] for cfg in provider_cfgs],
        active_cfg["provider"],
        [m["id"] for m in model_options],
    )

    return provider_cfgs, provider_cfg_map, active_cfg, model_options, default_api_base, default_api_key


def resolve_model_selection(
    model_id: str | None,
    *,
    provider_cfg_map: dict[str, dict],
    provider_cfgs: list[dict[str, Any]],
    active_provider_cfg: dict[str, Any],
    model_options: list[dict[str, Any]],
) -> dict[str, Any]:
    """Resolve a user-selected model_id to a full provider config."""
    selected = str(model_id or "").strip()
    if not selected:
        fallback_id = _provider_model_uid(
            active_provider_cfg["provider"],
            str(active_provider_cfg.get("default_model") or "")
        ) if active_provider_cfg.get("default_model") else ""
        selected = fallback_id or (model_options[0]["id"] if model_options else "")
    for provider, cfg in provider_cfg_map.items():
        prefix = f"{provider}_"
        if selected.startswith(prefix):
            raw_model = selected[len(prefix):].strip()
            if raw_model:
                return {
                    "model_uid": selected,
                    "provider": provider,
                    "api_base": cfg.get("api_base", ""),
                    "api_key": cfg.get("api_key", ""),
                    "raw_model": raw_model,
                }
    for cfg in provider_cfgs:
        models = set(cfg.get("models") or [])
        if selected in models:
            return {
                "model_uid": _provider_model_uid(cfg["provider"], selected),
                "provider": cfg["provider"],
                "api_base": cfg.get("api_base", ""),
                "api_key": cfg.get("api_key", ""),
                "raw_model": selected,
            }
    return {
        "model_uid": selected,
        "provider": active_provider_cfg["provider"],
        "api_base": active_provider_cfg.get("api_base", ""),
        "api_key": active_provider_cfg.get("api_key", ""),
        "raw_model": selected,
    }
