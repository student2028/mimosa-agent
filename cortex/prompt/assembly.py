"""System prompt assembly from CascadeConfig (prompt layer owns prompt logic)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cortex.config.settings import CascadeConfig


def build_default_system_prompt(
    config: CascadeConfig,
    *,
    use_prompt_caching: bool = False,
) -> str | list:
    from cortex.prompt.system import build_system_prompt

    pub = (config.public_base_url or "").strip()
    return build_system_prompt(
        workspace_paths=config.workspace_paths,
        workdir=config.workdir,
        use_prompt_caching=use_prompt_caching,
        public_base_url=pub or None,
    )


def get_effective_system_prompt(
    config: CascadeConfig,
    *,
    mode_prompt: str | None = None,
) -> str | list:
    """Build the effective system prompt with overrides applied."""
    use_cache = config.is_feature_enabled("CORTEX_PROMPT_CACHING")
    mode_prompt = (mode_prompt or "").strip() or None

    def _compose_string(base: str) -> str:
        parts: list[str] = []
        if config.prompt.system_prompt_prepend:
            parts.append(config.prompt.system_prompt_prepend)
        parts.append(base)
        if config.prompt.persona_prompt:
            parts.append(config.prompt.persona_prompt)
        if mode_prompt:
            parts.append(mode_prompt)
        if config.prompt.system_prompt_append:
            parts.append(config.prompt.system_prompt_append)
        return "\n\n".join(parts)

    if config.prompt.system_prompt_override is not None:
        if config.prompt.system_prompt_override_is_final:
            return config.prompt.system_prompt_override
        return _compose_string(config.prompt.system_prompt_override)

    if config.prompt.system_prompt:
        return _compose_string(config.prompt.system_prompt)

    built = build_default_system_prompt(config, use_prompt_caching=use_cache)

    if not use_cache or isinstance(built, str):
        return _compose_string(built)

    blocks: list[dict] = [built[0]]
    dynamic_parts: list[str] = []
    if config.prompt.system_prompt_prepend:
        dynamic_parts.append(config.prompt.system_prompt_prepend)
    for part in built[1:]:
        if isinstance(part, dict) and part.get("text"):
            dynamic_parts.append(part["text"])
    if config.prompt.persona_prompt:
        dynamic_parts.append(config.prompt.persona_prompt)
    if mode_prompt:
        dynamic_parts.append(mode_prompt)
    if config.prompt.system_prompt_append:
        dynamic_parts.append(config.prompt.system_prompt_append)
    if dynamic_parts:
        blocks.append({"type": "text", "text": "\n\n".join(dynamic_parts)})
    return blocks
