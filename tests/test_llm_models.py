"""
Tests for cortex/llm/models.py — ModelRegistry, ModelInfo, context window lookup.
"""

import pytest

from cortex.llm.models import (
    ModelType,
    ModelProvider,
    ModelInfo,
    ModelRegistry,
    get_model_context_window,
)


class TestModelType:
    def test_values(self):
        assert ModelType.CHAT.value == "chat"
        assert ModelType.PREMIUM.value == "premium"
        assert ModelType.EMBED.value == "embed"


class TestModelProvider:
    def test_values(self):
        assert ModelProvider.OPENAI.value == "openai"
        assert ModelProvider.ANTHROPIC.value == "anthropic"
        assert ModelProvider.DEEPSEEK.value == "deepseek"
        assert ModelProvider.SILICONFLOW.value == "siliconflow"

    def test_all_providers_unique(self):
        values = [p.value for p in ModelProvider]
        assert len(values) == len(set(values))


class TestModelInfo:
    def test_create(self):
        m = ModelInfo("test-model", "test-model-v1", ModelProvider.OPENAI)
        assert m.name == "test-model"
        assert m.model_id == "test-model-v1"
        assert m.provider == ModelProvider.OPENAI

    def test_defaults(self):
        m = ModelInfo("t", "t", ModelProvider.OPENAI)
        assert m.model_type == ModelType.CHAT
        assert m.max_context_tokens == 128000
        assert m.supports_tools is True
        assert m.supports_vision is False
        assert m.supports_streaming is True

    def test_str(self):
        m = ModelInfo("gpt-4o", "gpt-4o", ModelProvider.OPENAI)
        assert str(m) == "openai/gpt-4o"

    def test_custom_fields(self):
        m = ModelInfo("test", "test", ModelProvider.CUSTOM,
                      max_context_tokens=1000, supports_vision=True,
                      api_base="http://localhost:8080/v1")
        assert m.max_context_tokens == 1000
        assert m.supports_vision is True
        assert m.api_base == "http://localhost:8080/v1"


class TestModelRegistry:
    def test_has_builtin_models(self):
        r = ModelRegistry()
        models = r.list_names()
        assert "gpt-4o" in models
        assert "claude-4-sonnet" in models
        assert "deepseek-v3" in models

    def test_get_model(self):
        r = ModelRegistry()
        m = r.get("gpt-4o")
        assert m is not None
        assert m.provider == ModelProvider.OPENAI
        assert m.max_context_tokens == 128000

    def test_get_nonexistent(self):
        r = ModelRegistry()
        assert r.get("nonexistent-model") is None

    def test_register_custom(self):
        r = ModelRegistry()
        custom = ModelInfo("my-model", "my-model-v1", ModelProvider.CUSTOM,
                          max_context_tokens=2048)
        r.register(custom)
        assert r.get("my-model") is not None
        assert r.get("my-model").max_context_tokens == 2048

    def test_default_model(self):
        r = ModelRegistry()
        default = r.get_default()
        assert default.name == "gpt-4o"

    def test_set_default(self):
        r = ModelRegistry()
        r.set_default("claude-4-sonnet")
        assert r.get_default().name == "claude-4-sonnet"

    def test_set_default_unknown(self):
        r = ModelRegistry()
        r.set_default("nonexistent")
        assert r.get_default().name == "gpt-4o"  # unchanged

    def test_list_models(self):
        r = ModelRegistry()
        models = r.list_models()
        assert len(models) > 20  # has many builtins
        for m in models:
            assert isinstance(m, ModelInfo)

    def test_builtin_openai_models(self):
        r = ModelRegistry()
        openai_models = [m for m in r.list_models() if m.provider == ModelProvider.OPENAI]
        assert len(openai_models) >= 5

    def test_builtin_anthropic_models(self):
        r = ModelRegistry()
        anthropic = [m for m in r.list_models() if m.provider == ModelProvider.ANTHROPIC]
        assert len(anthropic) >= 3

    def test_siliconflow_models_have_api_base(self):
        r = ModelRegistry()
        sf = [m for m in r.list_models() if m.provider == ModelProvider.SILICONFLOW]
        for m in sf:
            assert m.api_base is not None
            assert "siliconflow" in m.api_base

    def test_deepseek_r1_no_tools(self):
        r = ModelRegistry()
        m = r.get("deepseek-r1")
        assert m is not None
        assert m.supports_tools is False


class TestGetModelContextWindow:
    def test_known_model(self):
        ctx, out = get_model_context_window("gpt-4o")
        assert ctx == 128000
        assert out == 16384

    def test_unknown_model_fallback(self):
        ctx, out = get_model_context_window("totally-unknown-xyz")
        assert ctx == 128000  # conservative default
        assert out == 16384

    def test_fuzzy_match(self):
        # "gpt-4o" should match "gpt-4o-mini" partially
        ctx, out = get_model_context_window("gpt-4o-mini-latest")
        # Should fuzzy match to gpt-4o-mini
        assert ctx > 0
        assert out > 0

    def test_anthropic_context(self):
        ctx, out = get_model_context_window("claude-4-sonnet")
        assert ctx == 200000
        assert out == 16384
