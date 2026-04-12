"""
Model Registry — model definitions and routing.

Implements the extensive MODEL_* enums found in the core engine,
supporting OpenAI, Anthropic, Google, xAI, DeepSeek, and custom models.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class ModelType(str, Enum):
    """Model type classification (from MODEL_TYPE_* enums)."""
    CHAT = "chat"
    COMPLETION = "completion"
    EMBED = "embed"
    QUERY = "query"
    LITE_FREE = "lite_free"
    LITE_PAID = "lite_paid"
    PREMIUM = "premium"


class ModelProvider(str, Enum):
    """Model provider (inferred from MODEL_* prefixes)."""
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"
    XAI = "xai"
    DEEPSEEK = "deepseek"
    META = "meta"
    QWEN = "qwen"
    MISTRAL = "mistral"
    MINIMAX = "minimax"
    GLM = "glm"
    KIMI = "kimi"
    SILICONFLOW = "siliconflow"
    CUSTOM = "custom"
    WINDSURF = "windsurf"  # internal models (SWE, Phoenix Alpha, etc.)


@dataclass
class ModelInfo:
    """
    Information about a single model.

    Corresponds to the model routing logic in the core engine that maps
    MODEL_* enum values to API endpoints and capabilities.
    """
    name: str               # display name (e.g., "gpt-4o")
    model_id: str           # API model ID sent to the provider
    provider: ModelProvider
    model_type: ModelType = ModelType.CHAT
    max_context_tokens: int = 128000
    max_output_tokens: int = 4096
    supports_tools: bool = True
    supports_vision: bool = False
    supports_streaming: bool = True
    api_base: str | None = None  # optional override endpoint
    extra: dict = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.provider.value}/{self.name}"


class ModelRegistry:
    """
    Registry of available models.

    In the original core engine, models are defined via protobuf enums
    (MODEL_CHAT_GPT_4, MODEL_CLAUDE_4_SONNET, etc.) and routed to
    different inference endpoints. This Python version provides a
    simplified but extensible registry.
    """

    def __init__(self) -> None:
        self._models: dict[str, ModelInfo] = {}
        self._default_model: str | None = None
        self._register_builtin_models()

    def register(self, model: ModelInfo) -> None:
        """Register a model."""
        self._models[model.name] = model

    def get(self, name: str) -> ModelInfo | None:
        """Get model info by name."""
        return self._models.get(name)

    def get_default(self) -> ModelInfo:
        """Get the default model."""
        if self._default_model and self._default_model in self._models:
            return self._models[self._default_model]
        # Fallback to first registered model
        return next(iter(self._models.values()))

    def set_default(self, name: str) -> None:
        """Set the default model by name."""
        if name in self._models:
            self._default_model = name

    def list_models(self) -> list[ModelInfo]:
        """List all registered models."""
        return list(self._models.values())

    def list_names(self) -> list[str]:
        """List all model names."""
        return list(self._models.keys())

    def _register_builtin_models(self) -> None:
        """
        Register known models with accurate context windows.

        Data sources:
        - core engine internal design (MODEL_* enums)
        - Official provider documentation
        """
        builtins = [
            # ── OpenAI ──
            ModelInfo("gpt-4o", "gpt-4o", ModelProvider.OPENAI,
                      max_context_tokens=128000, max_output_tokens=16384,
                      supports_vision=True),
            ModelInfo("gpt-4o-mini", "gpt-4o-mini", ModelProvider.OPENAI,
                      max_context_tokens=128000, max_output_tokens=16384),
            ModelInfo("gpt-4.1", "gpt-4.1", ModelProvider.OPENAI,
                      max_context_tokens=1047576, max_output_tokens=32768),
            ModelInfo("gpt-4.1-mini", "gpt-4.1-mini", ModelProvider.OPENAI,
                      max_context_tokens=1047576, max_output_tokens=32768),
            ModelInfo("gpt-4.1-nano", "gpt-4.1-nano", ModelProvider.OPENAI,
                      max_context_tokens=1047576, max_output_tokens=32768),
            ModelInfo("gpt-4", "gpt-4", ModelProvider.OPENAI,
                      max_context_tokens=8192, max_output_tokens=4096),
            ModelInfo("gpt-4-turbo", "gpt-4-turbo", ModelProvider.OPENAI,
                      max_context_tokens=128000, max_output_tokens=4096,
                      supports_vision=True),
            ModelInfo("gpt-5", "gpt-5", ModelProvider.OPENAI,
                      max_context_tokens=256000, max_output_tokens=32768),
            ModelInfo("gpt-5-mini", "gpt-5-mini", ModelProvider.OPENAI,
                      max_context_tokens=256000, max_output_tokens=32768),
            ModelInfo("o1", "o1", ModelProvider.OPENAI,
                      max_context_tokens=200000, max_output_tokens=100000),
            ModelInfo("o1-mini", "o1-mini", ModelProvider.OPENAI,
                      max_context_tokens=128000, max_output_tokens=65536),
            ModelInfo("o3", "o3", ModelProvider.OPENAI,
                      max_context_tokens=200000, max_output_tokens=100000),
            ModelInfo("o3-mini", "o3-mini", ModelProvider.OPENAI,
                      max_context_tokens=200000, max_output_tokens=100000),
            ModelInfo("o3-pro", "o3-pro", ModelProvider.OPENAI,
                      max_context_tokens=200000, max_output_tokens=100000),
            ModelInfo("o4-mini", "o4-mini", ModelProvider.OPENAI,
                      max_context_tokens=200000, max_output_tokens=100000),
            ModelInfo("codex-mini", "codex-mini-latest", ModelProvider.OPENAI,
                      max_context_tokens=192000, max_output_tokens=16384),

            # ── Anthropic ──
            ModelInfo("claude-4-sonnet", "claude-sonnet-4-20250514", ModelProvider.ANTHROPIC,
                      max_context_tokens=200000, max_output_tokens=16384,
                      supports_vision=True),
            ModelInfo("claude-4-opus", "claude-opus-4-20250514", ModelProvider.ANTHROPIC,
                      max_context_tokens=200000, max_output_tokens=32768,
                      supports_vision=True),
            ModelInfo("claude-4.5-sonnet", "claude-4-5-sonnet", ModelProvider.ANTHROPIC,
                      max_context_tokens=200000, max_output_tokens=16384,
                      supports_vision=True),
            ModelInfo("claude-3.7-sonnet", "claude-3-7-sonnet-20250219", ModelProvider.ANTHROPIC,
                      max_context_tokens=200000, max_output_tokens=16384,
                      supports_vision=True),
            ModelInfo("claude-3.5-sonnet", "claude-3-5-sonnet-20241022", ModelProvider.ANTHROPIC,
                      max_context_tokens=200000, max_output_tokens=8192,
                      supports_vision=True),
            ModelInfo("claude-3-opus", "claude-3-opus-20240229", ModelProvider.ANTHROPIC,
                      max_context_tokens=200000, max_output_tokens=4096,
                      supports_vision=True),

            # ── Google ──
            ModelInfo("gemma-4-31b-it", "gemma-4-31b-it", ModelProvider.GOOGLE,
                      max_context_tokens=131072, max_output_tokens=8192),
            ModelInfo("gemma-4-26b-it", "gemma-4-26b-it", ModelProvider.GOOGLE,
                      max_context_tokens=131072, max_output_tokens=8192),
            ModelInfo("gemini-2.5-pro", "gemini-2.5-pro-preview-06-05", ModelProvider.GOOGLE,
                      max_context_tokens=1048576, max_output_tokens=65536,
                      supports_vision=True),
            ModelInfo("gemini-2.5-flash", "gemini-2.5-flash-preview-05-20", ModelProvider.GOOGLE,
                      max_context_tokens=1048576, max_output_tokens=65536,
                      supports_vision=True),
            ModelInfo("gemini-3.0-pro", "gemini-3.0-pro", ModelProvider.GOOGLE,
                      max_context_tokens=1048576, max_output_tokens=65536),

            # ── xAI ──
            ModelInfo("grok-3", "grok-3", ModelProvider.XAI,
                      max_context_tokens=131072, max_output_tokens=16384),
            ModelInfo("grok-3-mini", "grok-3-mini", ModelProvider.XAI,
                      max_context_tokens=131072, max_output_tokens=16384),
            ModelInfo("grok-2", "grok-2", ModelProvider.XAI,
                      max_context_tokens=131072, max_output_tokens=8192),

            # ── DeepSeek ──
            ModelInfo("deepseek-r1", "deepseek-reasoner", ModelProvider.DEEPSEEK,
                      max_context_tokens=64000, max_output_tokens=8192,
                      supports_tools=False),
            ModelInfo("deepseek-v3", "deepseek-chat", ModelProvider.DEEPSEEK,
                      max_context_tokens=64000, max_output_tokens=8192),
            ModelInfo("deepseek-v3-0324", "deepseek-chat-v3-0324", ModelProvider.DEEPSEEK,
                      max_context_tokens=64000, max_output_tokens=8192),

            # ── Meta (Llama) ──
            ModelInfo("llama-3.3-70b", "llama-3.3-70b-instruct", ModelProvider.META,
                      max_context_tokens=128000, max_output_tokens=4096),
            ModelInfo("llama-3.1-70b", "llama-3.1-70b-instruct", ModelProvider.META,
                      max_context_tokens=128000, max_output_tokens=4096),
            ModelInfo("llama-4-maverick", "llama-4-maverick-17b-128e", ModelProvider.META,
                      max_context_tokens=1048576, max_output_tokens=16384),

            # ── Qwen ──
            ModelInfo("qwen-3-coder", "qwen3-coder-480b-instruct", ModelProvider.QWEN,
                      max_context_tokens=131072, max_output_tokens=16384),
            ModelInfo("qwen-2.5-coder-32b", "qwen2.5-coder-32b-instruct", ModelProvider.QWEN,
                      max_context_tokens=131072, max_output_tokens=8192),
            ModelInfo("qwen-3-235b", "qwen3-235b-a22b", ModelProvider.QWEN,
                      max_context_tokens=131072, max_output_tokens=16384),

            # ── Kimi ──
            ModelInfo("kimi-k2", "kimi-k2", ModelProvider.KIMI,
                      max_context_tokens=131072, max_output_tokens=16384),

            # ── MiniMax ──
            ModelInfo("minimax-m2", "minimax-m2", ModelProvider.MINIMAX,
                      max_context_tokens=1048576, max_output_tokens=16384),

            # ── GLM ──
            ModelInfo("glm-4.5", "glm-4.5", ModelProvider.GLM,
                      max_context_tokens=128000, max_output_tokens=8192),

            # ── Mistral ──
            ModelInfo("mistral-large", "mistral-large-latest", ModelProvider.MISTRAL,
                      max_context_tokens=128000, max_output_tokens=8192),
            ModelInfo("codestral", "codestral-latest", ModelProvider.MISTRAL,
                      max_context_tokens=256000, max_output_tokens=8192),

            # ── SiliconFlow (硅基流动) ──
            ModelInfo("Pro/zai-org/GLM-5", "Pro/zai-org/GLM-5", ModelProvider.SILICONFLOW,
                      max_context_tokens=128000, max_output_tokens=16384,
                      api_base="https://api.siliconflow.cn/v1/"),
            ModelInfo("Pro/MiniMaxAI/MiniMax-M2.5", "Pro/MiniMaxAI/MiniMax-M2.5", ModelProvider.SILICONFLOW,
                      max_context_tokens=1048576, max_output_tokens=16384,
                      api_base="https://api.siliconflow.cn/v1/"),
            ModelInfo("Pro/moonshotai/Kimi-K2.5", "Pro/moonshotai/Kimi-K2.5", ModelProvider.SILICONFLOW,
                      max_context_tokens=131072, max_output_tokens=16384,
                      api_base="https://api.siliconflow.cn/v1/"),
            ModelInfo("deepseek-ai/DeepSeek-V3.2", "deepseek-ai/DeepSeek-V3.2", ModelProvider.SILICONFLOW,
                      max_context_tokens=131072, max_output_tokens=16384,
                      api_base="https://api.siliconflow.cn/v1/"),
        ]
        for model in builtins:
            self.register(model)
        self._default_model = "gpt-4o"


# Global singleton registry
_global_registry: ModelRegistry | None = None


def get_model_registry() -> ModelRegistry:
    """Get or create the global model registry."""
    global _global_registry
    if _global_registry is None:
        _global_registry = ModelRegistry()
    return _global_registry


def get_model_context_window(model_name: str) -> tuple[int, int]:
    """
    Get (context_window, max_output_tokens) for a model.

    Looks up the model in the registry. Falls back to conservative
    defaults if the model is not registered.

    Returns:
        (max_context_tokens, max_output_tokens)
    """
    registry = get_model_registry()
    info = registry.get(model_name)
    if info:
        return info.max_context_tokens, info.max_output_tokens

    # Fuzzy match: try partial name match
    for name, m in registry._models.items():
        if model_name in name or name in model_name:
            return m.max_context_tokens, m.max_output_tokens

    # Conservative fallback — 16384 is standard for modern agentic models
    return 128000, 16384


def model_supports_vision(model_name: str) -> bool:
    """
    Check if a model supports multimodal vision inputs.

    Looks up the model in the registry. Falls back to name heuristics
    if the model is not registered.
    """
    registry = get_model_registry()
    info = registry.get(model_name)
    if info:
        return info.supports_vision

    # Fuzzy match: try partial name match
    for name, m in registry._models.items():
        if model_name in name or name in model_name:
            return m.supports_vision

    # Fallback heuristic
    lower_name = model_name.lower()
    return any(v in lower_name for v in ["gpt-4o", "sonnet", "vision", "opus", "vl", "pro-32k", "gemini", "glm-4v", "kimi"])
