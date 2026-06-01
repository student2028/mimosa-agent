"""
Tests for cortex/providers.py — Provider discovery and model resolution.
"""

import os
import pytest
from unittest.mock import patch

from cortex.extensions.providers import init_providers, resolve_model_selection


class TestInitProviders:
    """Tests for provider auto-discovery from environment."""

    def test_returns_expected_shapes(self):
        """init_providers returns 6-tuple."""
        result = init_providers()
        assert isinstance(result, tuple)
        assert len(result) == 6
        cfgs, cfg_map, active_cfg, model_options, api_base, api_key = result
        assert isinstance(cfgs, list)
        assert isinstance(cfg_map, dict)
        assert isinstance(active_cfg, dict)
        assert isinstance(model_options, list)
        assert isinstance(api_base, str)
        assert isinstance(api_key, str)

    def test_with_env_vars(self):
        """Provider env vars are picked up."""
        env = {
            "TESTPROV_API_KEY": "test-key-123",
            "TESTPROV_API_BASE": "https://test.com/v1",
            "TESTPROV_MODELS": "model-a,model-b",
            "ACTIVE_PROVIDER": "testprov",
        }
        with patch.dict(os.environ, env):
            cfgs, cfg_map, active, opts, _, _ = init_providers()
            assert "testprov" in cfg_map
            assert cfg_map["testprov"]["api_key"] == "test-key-123"


class TestResolveModelSelection:
    """Tests for model-to-provider resolution."""

    def _make_context(self) -> tuple:
        """Create a test provider context."""
        cfg_map = {
            "openai": {"provider": "openai", "api_key": "openai-test-key", "api_base": "https://api.openai.com/v1", "models": ["gpt-4o"]},
            "anthropic": {"provider": "anthropic", "api_key": "anthro-key", "api_base": "https://api.anthropic.com", "models": ["claude-3-opus"]},
        }
        cfgs = list(cfg_map.values())
        active = cfg_map["openai"]
        options = [
            {"id": "openai_gpt-4o", "raw_model": "gpt-4o", "provider": "openai"},
            {"id": "anthropic_claude-3-opus", "raw_model": "claude-3-opus", "provider": "anthropic"},
        ]
        return cfg_map, cfgs, active, options

    def test_prefixed_model(self):
        """provider_model syntax routes to correct provider."""
        cfg_map, cfgs, active, opts = self._make_context()
        result = resolve_model_selection(
            "anthropic_claude-3-opus",
            provider_cfg_map=cfg_map,
            provider_cfgs=cfgs,
            active_provider_cfg=active,
            model_options=opts,
        )
        assert result["raw_model"] == "claude-3-opus"
        assert result["api_key"] == "anthro-key"

    def test_unknown_model_falls_back(self):
        """Unknown model falls back to active provider."""
        cfg_map, cfgs, active, opts = self._make_context()
        result = resolve_model_selection(
            "unknown-model",
            provider_cfg_map=cfg_map,
            provider_cfgs=cfgs,
            active_provider_cfg=active,
            model_options=opts,
        )
        assert result["provider"] == "openai"  # falls back to active
        assert result["raw_model"] == "unknown-model"

    def test_empty_model(self):
        """Empty model string resolves to default."""
        cfg_map, cfgs, active, opts = self._make_context()
        active["default_model"] = "gpt-4o"
        result = resolve_model_selection(
            "",
            provider_cfg_map=cfg_map,
            provider_cfgs=cfgs,
            active_provider_cfg=active,
            model_options=opts,
        )
        assert result["raw_model"]  # should resolve to something

    def test_raw_model_name_match(self):
        """Raw model name without prefix still resolves."""
        cfg_map, cfgs, active, opts = self._make_context()
        result = resolve_model_selection(
            "gpt-4o",
            provider_cfg_map=cfg_map,
            provider_cfgs=cfgs,
            active_provider_cfg=active,
            model_options=opts,
        )
        assert result["raw_model"] == "gpt-4o"
        assert result["provider"] == "openai"

    def test_none_model(self):
        """None model string resolves to default."""
        cfg_map, cfgs, active, opts = self._make_context()
        active["default_model"] = "gpt-4o"
        result = resolve_model_selection(
            None,
            provider_cfg_map=cfg_map,
            provider_cfgs=cfgs,
            active_provider_cfg=active,
            model_options=opts,
        )
        assert result["raw_model"]

    def test_whitespace_only_model(self):
        """Whitespace-only model string resolves to default."""
        cfg_map, cfgs, active, opts = self._make_context()
        active["default_model"] = "gpt-4o"
        result = resolve_model_selection(
            "   ",
            provider_cfg_map=cfg_map,
            provider_cfgs=cfgs,
            active_provider_cfg=active,
            model_options=opts,
        )
        assert result["raw_model"]


class TestProviderModelUID:
    """Tests for the model UID generation."""

    def test_uid_format(self):
        from cortex.extensions.providers import _provider_model_uid
        assert _provider_model_uid("openai", "gpt-4o") == "openai_gpt-4o"
        assert _provider_model_uid("anthropic", "claude-3") == "anthropic_claude-3"

    def test_uid_with_special_chars(self):
        from cortex.extensions.providers import _provider_model_uid
        uid = _provider_model_uid("provider", "model/v2.1")
        assert uid == "provider_model/v2.1"


class TestDiscoverProviderNames:
    """Tests for auto-discovery of providers from env vars."""

    def test_active_provider_env(self):
        from cortex.extensions.providers import _discover_provider_names
        with patch.dict(os.environ, {"ACTIVE_PROVIDER": "custom", "CUSTOM_MODELS": "m1"}, clear=False):
            providers = _discover_provider_names()
            assert "custom" in providers

    def test_fallback_to_silicon(self):
        from cortex.extensions.providers import _discover_provider_names
        clean_env = {k: v for k, v in os.environ.items()
                     if not k.endswith(("_MODELS", "_API_BASE", "_API_KEY", "_DEFAULT_MODEL"))
                     and k != "ACTIVE_PROVIDER"}
        with patch.dict(os.environ, clean_env, clear=True):
            providers = _discover_provider_names()
            assert "silicon" in providers

    def test_disabled_provider_excluded(self):
        env = {
            "TESTX_MODELS": "model-a",
            "TESTX_API_BASE": "http://localhost",
            "TESTX_DISABLED": "true",
        }
        with patch.dict(os.environ, env):
            from cortex.extensions.providers import _load_provider_configs
            configs = _load_provider_configs()
            provider_names = [c["provider"] for c in configs]
            assert "testx" not in provider_names
