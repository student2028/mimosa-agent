"""
Cascade configuration — execution settings and constraints.

Implements the core component.CascadeConfig and related settings:
  - Model selection and routing
  - Execution limits (max invocations, timeouts)
  - Tool set selection (what tools are available)
  - Command auto-execution policy
  - Prompt section configuration
  - Hook configuration
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


# Injected when ``CascadeConfig.coordinator_mode`` is True (Phase 5.3 swarm).
COORDINATOR_MODE_APPEND = (
    "\n\n## Coordinator mode\n"
    "You are a Coordinator. When faced with complex full-stack tasks, DO NOT write code yourself. "
    "Instead, use `team_create` to spawn specialized sub-agents. Delegate distinct scopes to them in parallel, "
    "use `send_message` and `await_message` to communicate with teammates, and only step in to unblock or "
    "verify the final result."
)


def _apply_coordinator_mode_prompt_string(s: str) -> str:
    return s + COORDINATOR_MODE_APPEND


def _apply_coordinator_mode_prompt(built: str | list) -> str | list:
    if isinstance(built, str):
        return _apply_coordinator_mode_prompt_string(built)
    if isinstance(built, list) and built:
        blocks = list(built)
        last = blocks[-1]
        if isinstance(last, dict) and last.get("type") == "text":
            blocks[-1] = {
                **last,
                "text": (last.get("text") or "") + COORDINATOR_MODE_APPEND,
            }
        else:
            blocks.append({"type": "text", "text": COORDINATOR_MODE_APPEND.strip()})
        return blocks
    return built


def _apply_coordinator_mode_prompt_any(out: str | list) -> str | list:
    if isinstance(out, str):
        return _apply_coordinator_mode_prompt_string(out)
    return _apply_coordinator_mode_prompt(out)


class CascadeRunStatus(str, Enum):
    """Current run status (from CASCADE_RUN_STATUS_*)."""
    IDLE = "idle"
    RUNNING = "running"
    BUSY = "busy"
    CANCELING = "canceling"


class AgentToolSet(str, Enum):
    """
    Which tool set to use (from CASCADE_AGENT_TOOL_SET_*).

    Controls which tools are available to the LLM.
    """
    UNSPECIFIED = "unspecified"
    FULL = "full"                      # All tools available
    COMMAND_AND_EDITS = "command_and_edits"  # Only command + edit tools
    NO_SEARCH = "no_search"            # Everything except search
    ONLY_COMMAND = "only_command"       # Only terminal commands


class CommandAutoExecution(str, Enum):
    """
    Command auto-execution policy (from CASCADE_COMMANDS_AUTO_EXECUTION_*).

    Controls whether terminal commands run automatically or need user approval.
    """
    UNSPECIFIED = "unspecified"
    DISABLED = "disabled"   # Never auto-execute
    OFF = "off"             # Default off
    AUTO = "auto"           # Smart auto-decision
    EAGER = "eager"         # Always auto-execute (risky)


class PlanMode(str, Enum):
    """Planning mode (from PLAN_MODE_*)."""
    OFF = "off"
    AGENTIC = "agentic"
    CONVERSATIONAL = "conversational"


class HookAction(str, Enum):
    """
    Agent lifecycle hook actions (from HOOK_AGENT_ACTION_*).

    Hooks fire at specific points in the execution to allow
    modification or blocking of behavior.
    """
    PRE_USER_PROMPT = "pre_user_prompt"
    POST_READ_CODE = "post_read_code"
    PRE_WRITE_CODE = "pre_write_code"
    POST_WRITE_CODE = "post_write_code"
    PRE_RUN_COMMAND = "pre_run_command"
    POST_RUN_COMMAND = "post_run_command"
    PRE_MCP_TOOL_USE = "pre_mcp_tool_use"
    POST_MCP_TOOL_USE = "post_mcp_tool_use"


@dataclass
class HookConfig:
    """Configuration for a single hook."""
    action: HookAction
    enabled: bool = True
    handler: Any = None  # callable or None

    def should_fire(self) -> bool:
        return self.enabled and self.handler is not None


@dataclass
class PromptSectionConfig:
    """
    Configuration for prompt sections.

    Implements the SectionOverrideMode system in the core engine:
    each section of the prompt (system, tools, memory, context, history)
    can be prepended, appended, or overridden.
    """
    system_prompt: str = ""
    system_prompt_override: str | None = None  # Replace the base system prompt text
    system_prompt_override_is_final: bool = False  # True => bypass persona/mode/append and executor-side system augmentations
    system_prompt_prepend: str | None = None   # Prepend to system prompt
    persona_prompt: str | None = None          # Agent/profile persona prompt
    system_prompt_append: str | None = None    # Append to system prompt
    max_context_tokens: int = 0   # 0 = auto-detect from model registry
    max_output_tokens: int = 0    # 0 = auto-detect from model registry
    compact_threshold: float = 0.8  # Compact when context reaches 80% of window
    max_history_messages: int = 100  # Limit conversation history length
    truncation_strategy: str = "tail"  # 'tail' or 'head'

    # Marathon token budget (Phase 5): minimum total tokens before finish is honored
    token_target: int = 0  # 0 = disabled; e.g. 500_000 minimum session tokens
    token_target_floor_ratio: float = 0.8  # finish allowed only when used >= target * ratio


@dataclass
class CascadeConfig:
    """
    Complete configuration for a Cascade execution.

    This is the Python equivalent of CortexConfig + CascadeConfig
    from the core engine. Controls every aspect of the Agent's behavior.
    """
    # Identity
    session_id: str = ""

    # Mode (ask / plan / verify / code)
    mode: str = "code"

    # Model — portable default (server/CLI can override via env or args)
    model: str = "gpt-4o"
    utility_model: str = ""  # 后台任务模型（记忆总结/上下文压缩），留空则 fallback 到 model
    utility_api_base: str = ""  # 后台任务 API 地址，留空则 fallback 到 api_base
    utility_api_key: str = ""  # 后台任务 API Key，留空则 fallback 到 api_key
    api_key: str | None = None
    api_base: str | None = None
    temperature: float = 0.0

    # Execution limits
    max_invocations: int = 50          # Max tool call iterations
    step_timeout_seconds: int = 120    # Timeout per tool execution
    total_timeout_seconds: int = 600   # Total execution timeout

    # Tool set
    tool_set: AgentToolSet = AgentToolSet.FULL
    disabled_tools: set[str] = field(default_factory=set)
    allowed_tools: set[str] = field(default_factory=set)  # Whitelist: empty = all
    skills_paths: list[str] = field(default_factory=list)  # Per-agent skill dirs
    enabled_mcp_tools: bool = True

    # Command policy
    command_auto_execution: CommandAutoExecution = CommandAutoExecution.AUTO

    # Planning
    plan_mode: PlanMode = PlanMode.OFF

    # Coordinator (Phase 5.3): orchestrate specialist sub-sessions via team_create / send_message / await_message
    coordinator_mode: bool = False
    swarm_worker_role: str = ""  # set on teammate executors; empty = main orchestrator

    # Workspace
    workspace_paths: list[str] = field(default_factory=list)
    workdir: str | None = None

    # HTTP origin clients use to reach this API (e.g. same URL as mobile app backend).
    # Set by the server from the incoming request; falls back to ``CORTEX_PUBLIC_BASE_URL`` in prompt text.
    public_base_url: str = ""
    allowed_paths: list[str] | None = None  # None = unrestricted

    # Prompt
    prompt: PromptSectionConfig = field(default_factory=PromptSectionConfig)

    # Hooks
    hooks: list[HookConfig] = field(default_factory=list)

    # External stop hook (shell): runs before each tool; non-zero exit blocks the tool
    stop_hook_cmd: str = ""

    # Embedding
    embedding_model: str = "BAAI/bge-m3"
    embedding_dims: int = 1024
    embedding_api_base: str = "https://api.siliconflow.cn/v1/"
    embedding_api_key: str | None = None

    # Memory
    memory_enabled: bool = True
    memory_file: str = ""
    core_memory_file: str = ""
    max_memories: int = 100
    active_memory_limit: int = 6
    search_memory_limit: int = 8
    auto_memory_min_conversation_chars: int = 160
    auto_memory_max_input_chars: int = 6000
    auto_memory_max_items: int = 3

    # Checkpoints
    checkpoint_enabled: bool = True
    checkpoint_dir: str = ""

    # Feature flags (mirrors Unleash flags from the binary)
    feature_flags: dict[str, bool] = field(default_factory=lambda: {
        "CASCADE_ENABLE_MCP_TOOLS": True,
        "CASCADE_ENABLE_AUTOMATED_MEMORIES": True,
        "CASCADE_ENABLE_KI_DISTILLATION": False,
        "CASCADE_AUTO_FIX_LINTS": False,
        "CASCADE_USER_MEMORIES_IN_SYS_PROMPT": True,
        "CASCADE_WEB_APP_DEPLOYMENTS_ENABLED": False,
        "CASCADE_USE_REPLACE_CONTENT_EDIT_TOOL": True,
        # Anthropic-style prompt caching: split static rules vs dynamic project/memory (off by default)
        "CORTEX_PROMPT_CACHING": False,
    })

    # Logging
    log_level: str = "INFO"
    log_file: str | None = None

    # Search Engine Default
    search_engine: str = "google"
    search_provider: str = "browser"  # 'browser' or 'tavily'

    @property
    def effective_utility_model(self) -> str:
        """后台任务使用的模型，优先使用 utility_model，为空则 fallback 到对话模型。"""
        return self.utility_model or self.model

    def is_feature_enabled(self, flag: str) -> bool:
        """Check if a feature flag is enabled."""
        return self.feature_flags.get(flag, False)

    def get_effective_system_prompt(self, *, mode_prompt: str | None = None) -> str | list:
        """Build the effective system prompt with overrides applied.

        Returns a string for maximum compatibility, or a list of content blocks
        when ``CORTEX_PROMPT_CACHING`` is enabled and the default prompt builder
        returns cached blocks (Anthropic prompt caching).
        """
        use_cache = self.is_feature_enabled("CORTEX_PROMPT_CACHING")
        mode_prompt = (mode_prompt or "").strip() or None

        def _compose_string(base: str) -> str:
            parts: list[str] = []
            if self.prompt.system_prompt_prepend:
                parts.append(self.prompt.system_prompt_prepend)
            parts.append(base)
            if self.prompt.persona_prompt:
                parts.append(self.prompt.persona_prompt)
            if mode_prompt:
                parts.append(mode_prompt)
            if self.prompt.system_prompt_append:
                parts.append(self.prompt.system_prompt_append)
            return "\n\n".join(parts)

        if self.prompt.system_prompt_override is not None:
            if self.prompt.system_prompt_override_is_final:
                out = self.prompt.system_prompt_override
                if self.coordinator_mode:
                    out = _apply_coordinator_mode_prompt_any(out)
                return out

            merged = _compose_string(self.prompt.system_prompt_override)
            if self.coordinator_mode:
                merged = _apply_coordinator_mode_prompt_string(merged)
            return merged

        # Fully custom base prompt: keep a single string (no cache split).
        if self.prompt.system_prompt:
            merged = _compose_string(self.prompt.system_prompt)
            if self.coordinator_mode:
                merged = _apply_coordinator_mode_prompt_string(merged)
            return merged

        built = self._default_system_prompt(use_prompt_caching=use_cache)

        if self.coordinator_mode:
            built = _apply_coordinator_mode_prompt(built)

        if not use_cache or isinstance(built, str):
            return _compose_string(built)

        # built is list[dict]: [cached core, dynamic sections...]
        blocks: list[dict] = [built[0]]
        dynamic_parts: list[str] = []
        if self.prompt.system_prompt_prepend:
            dynamic_parts.append(self.prompt.system_prompt_prepend)
        for part in built[1:]:
            if isinstance(part, dict) and part.get("text"):
                dynamic_parts.append(part["text"])
        if self.prompt.persona_prompt:
            dynamic_parts.append(self.prompt.persona_prompt)
        if mode_prompt:
            dynamic_parts.append(mode_prompt)
        if self.prompt.system_prompt_append:
            dynamic_parts.append(self.prompt.system_prompt_append)
        if dynamic_parts:
            blocks.append({"type": "text", "text": "\n\n".join(dynamic_parts)})
        return blocks

    def fire_hook(self, action: HookAction, context: dict | None = None) -> bool:
        """
        Fire a lifecycle hook.

        Returns True if the action should proceed, False to block it.
        Implements the core component system.
        """
        for hook in self.hooks:
            if hook.action == action and hook.should_fire():
                try:
                    result = hook.handler(context or {})
                    if result is False:
                        return False
                except Exception as e:
                    logger.warning("Hook %s raised, blocking action (fail-closed): %s", action.value, e)
                    return False
        return True

    def _default_system_prompt(self, *, use_prompt_caching: bool = False) -> str | list:
        """Default system prompt matching core patterns from the core engine."""
        from cortex.system_prompt import build_system_prompt

        pub = (self.public_base_url or "").strip()
        return build_system_prompt(
            workspace_paths=self.workspace_paths,
            workdir=self.workdir,
            use_prompt_caching=use_prompt_caching,
            public_base_url=pub or None,
        )

    @classmethod
    def from_env(cls) -> CascadeConfig:
        """Create config from environment variables.

        Supports dynamic multi-provider configuration via ACTIVE_PROVIDER.
        For example: ACTIVE_PROVIDER=local2 implies reading LOCAL2_API_KEY.
        Fallback Priority: ACTIVE_PROVIDER_* > SILICON_* > OPENAI_* > LLM_*
        """
        config = cls()
        
        provider = os.environ.get("ACTIVE_PROVIDER", "").upper()
        
        def get_env_with_fallback(suffix: str, default: str | None = None) -> str | None:
            # 1. Try ACTIVE_PROVIDER specific (e.g., LOCAL2_API_KEY)
            if provider:
                val = os.environ.get(f"{provider}_{suffix}")
                if val: return val
            
            # 2. Try generic fallbacks
            return (
                os.environ.get(f"SILICON_{suffix}")
                or os.environ.get(f"OPENAI_{suffix}")
                or os.environ.get(f"LLM_{suffix}")
                or default
            )

        config.api_key = get_env_with_fallback("API_KEY")
        # SILICON_ENDPOINT is a legacy equivalent for API_BASE in some places, check both
        config.api_base = get_env_with_fallback("API_BASE") or os.environ.get("SILICON_ENDPOINT")
        
        # Read default model logic (provider specific has DEFAULT_MODEL, generic has MODEL)
        default_model = None
        if provider:
            default_model = os.environ.get(f"{provider}_DEFAULT_MODEL")
            
        config.model = (
            default_model
            or get_env_with_fallback("MODEL", "gpt-4o")
        )

        # Model parameters
        temp_str = get_env_with_fallback("TEMPERATURE")
        if temp_str is not None:
            try:
                config.temperature = float(temp_str)
            except ValueError:
                logger.warning(f"Invalid TEMPERATURE value: {temp_str}")
                
        max_ctx_str = get_env_with_fallback("MAX_CONTEXT_TOKENS")
        if max_ctx_str is not None:
            try:
                config.prompt.max_context_tokens = int(max_ctx_str)
            except ValueError:
                logger.warning(f"Invalid MAX_CONTEXT_TOKENS: {max_ctx_str}")
                
        max_out_str = get_env_with_fallback("MAX_OUTPUT_TOKENS")
        if max_out_str is not None:
            try:
                config.prompt.max_output_tokens = int(max_out_str)
            except ValueError:
                logger.warning(f"Invalid MAX_OUTPUT_TOKENS: {max_out_str}")

        # Utility model (记忆总结/上下文压缩等后台任务)
        config.utility_model = os.environ.get("UTILITY_MODEL", "")
        # 支持 UTILITY_PROVIDER 指向不同的 provider
        utility_provider = os.environ.get("UTILITY_PROVIDER", "").upper()
        if utility_provider:
            config.utility_api_base = os.environ.get(f"{utility_provider}_API_BASE", "")
            config.utility_api_key = os.environ.get(f"{utility_provider}_API_KEY", "")
        else:
            config.utility_api_base = os.environ.get("UTILITY_API_BASE", "")
            config.utility_api_key = os.environ.get("UTILITY_API_KEY", "")

        if os.environ.get("LLM_MAX_INVOCATIONS"):
            config.max_invocations = int(os.environ["LLM_MAX_INVOCATIONS"])

        # Embedding config
        if os.environ.get("EMBEDDING_MODEL"):
            config.embedding_model = os.environ["EMBEDDING_MODEL"]
        if os.environ.get("EMBEDDING_DIMS"):
            config.embedding_dims = int(os.environ["EMBEDDING_DIMS"])
        if os.environ.get("EMBEDDING_API_BASE"):
            config.embedding_api_base = os.environ["EMBEDDING_API_BASE"]
        config.embedding_api_key = (
            os.environ.get("EMBEDDING_API_KEY")
            or os.environ.get("SILICON_API_KEY")
        )

        _pc = os.environ.get("CORTEX_PROMPT_CACHING", "").strip().lower()
        if _pc in ("1", "true", "yes", "on"):
            config.feature_flags["CORTEX_PROMPT_CACHING"] = True
        elif _pc in ("0", "false", "no", "off"):
            config.feature_flags["CORTEX_PROMPT_CACHING"] = False

        _tt = os.environ.get("CORTEX_TOKEN_TARGET", "").strip()
        if _tt:
            try:
                config.prompt.token_target = int(_tt)
            except ValueError:
                logger.warning("Invalid CORTEX_TOKEN_TARGET: %s", _tt)

        # Parse default search engine
        _se = os.environ.get("SEARCH_ENGINE_DEFAULT", "").strip().lower()
        if _se in ("google", "sogou"):
            config.search_engine = _se
            
        _sp = os.environ.get("SEARCH_PROVIDER", "").strip().lower()
        if _sp in ("browser", "tavily"):
            config.search_provider = _sp

        _coord = os.environ.get("CORTEX_COORDINATOR_MODE", "").strip().lower()
        if _coord in ("1", "true", "yes", "on"):
            config.coordinator_mode = True

        config.workdir = os.environ.get("CORTEX_WORKDIR") or get_env_with_fallback("WORKDIR")

        return config

    def to_dict(self) -> dict:
        """Serialize config for checkpoint."""
        return {
            "session_id": self.session_id,
            "model": self.model,
            "max_invocations": self.max_invocations,
            "tool_set": self.tool_set.value,
            "command_auto_execution": self.command_auto_execution.value,
            "plan_mode": self.plan_mode.value,
            "workspace_paths": self.workspace_paths,
            "workdir": self.workdir,
            "memory_enabled": self.memory_enabled,
            "memory_file": self.memory_file,
            "core_memory_file": self.core_memory_file,
            "checkpoint_enabled": self.checkpoint_enabled,
            "feature_flags": self.feature_flags,
        }
