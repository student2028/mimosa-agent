"""Cascade prompt assembly — system prompt, skills, memory, history."""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from cortex.llm.message import ChatMessage
from cortex.memory.extractor import extract_session_memories
from cortex.memory.manager import compact_tool_results_for_llm

if TYPE_CHECKING:
    from cortex.config.settings import CascadeConfig
    from cortex.core.engine import CascadeExecutor
    from cortex.llm.client import LLMClient
    from cortex.memory.manager import MemoryManager

logger = logging.getLogger(__name__)


def schedule_core_memory_extraction(
    *,
    messages: list[ChatMessage],
    memory_manager: MemoryManager | None,
    config: CascadeConfig,
    get_utility_llm: Callable[[], LLMClient],
) -> None:
    """Fire-and-forget passive Core Memory extraction at end of a cascade turn."""
    if not messages or not memory_manager or not memory_manager.core_memory:
        return
    if not config.memory_enabled:
        return
    if not config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES"):
        return

    async def _run() -> None:
        try:
            await extract_session_memories(
                messages,
                memory_manager,
                llm_client=get_utility_llm(),
                model=config.effective_utility_model,
            )
        except Exception as e:
            logger.warning("Core memory session extraction failed (non-fatal): %s", e)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None:
        loop.create_task(_run())
    else:
        threading.Thread(
            target=lambda: asyncio.run(_run()),
            name="cortex-core-memory-extract",
            daemon=True,
        ).start()


def append_skills_to_system_prompt(
    system_prompt: str | list,
    skills_section: str,
) -> str | list:
    """Append the skills index to the system prompt, preserving cache boundaries."""
    if not skills_section:
        return system_prompt
    if isinstance(system_prompt, str):
        return system_prompt + "\n\n" + skills_section
    blocks = list(system_prompt)
    if len(blocks) == 1 and isinstance(blocks[0], dict) and blocks[0].get("cache_control"):
        blocks.append({"type": "text", "text": skills_section})
        return blocks
    last = blocks[-1]
    if isinstance(last, dict) and last.get("type") == "text":
        blocks[-1] = {
            **last,
            "text": (last.get("text") or "") + "\n\n" + skills_section,
        }
    else:
        blocks.append({"type": "text", "text": skills_section})
    return blocks


def resolve_skills(executor: CascadeExecutor) -> list:
    from cortex.extensions.skills import discover_skills
    from cortex.config.env import get_real_home

    all_discovered: list = []
    user_skills_dir = get_real_home() / ".agents" / "skills"
    all_discovered.extend(discover_skills(user_skills_dir))
    cwd_skills = Path.cwd() / "skills"
    if cwd_skills.exists():
        all_discovered.extend(discover_skills(cwd_skills))
    if executor.config.checkpoint_dir:
        project_skills_dir = Path(executor.config.checkpoint_dir).parent / "skills"
        if project_skills_dir != cwd_skills:
            all_discovered.extend(discover_skills(project_skills_dir))

    if not executor.config.skills_paths:
        return all_discovered

    allowed = set(executor.config.skills_paths)
    final_skills = [
        s for s in all_discovered if s.name in allowed or s.path in allowed
    ]
    known_names = {s.name for s in all_discovered}
    known_paths = {s.path for s in all_discovered}
    for sp in allowed:
        if sp not in known_names and sp not in known_paths:
            resolved = Path(sp).expanduser()
            if resolved.is_dir():
                final_skills.extend(discover_skills(resolved))
    return final_skills


def uses_final_system_prompt_override(executor: CascadeExecutor) -> bool:
    return (
        executor.config.prompt.system_prompt_override is not None
        and executor.config.prompt.system_prompt_override_is_final
    )


def build_prompt(
    executor: CascadeExecutor,
    user_input: str,
    active_files: list[str] | None,
) -> list[ChatMessage]:
    """Build the complete prompt for the LLM (sync path)."""
    messages: list[ChatMessage] = []
    isolated = uses_final_system_prompt_override(executor)

    system_prompt = executor.config.get_effective_system_prompt(
        mode_prompt=executor._mode_profile.system_prompt or None
    )
    if not isolated:
        from cortex.extensions.skills import build_skills_prompt_section

        skills_section = build_skills_prompt_section(resolve_skills(executor))
        system_prompt = append_skills_to_system_prompt(system_prompt, skills_section)

    messages.append(ChatMessage.system(system_prompt))

    if not isolated and executor.memory_manager and executor.config.memory_enabled:
        messages = executor.memory_manager.inject_into_prompt(
            messages,
            active_files=active_files,
            conversation_id=executor._trajectory.id if executor._trajectory else None,
            active_limit=executor.config.active_memory_limit,
            retrieval_query=user_input,
            retrieved_limit=min(3, executor.config.search_memory_limit),
        )

    if executor._trajectory:
        messages.extend(executor._trajectory.build_message_history())

    messages = compact_tool_results_for_llm(messages)
    if not isolated:
        executor._inject_marathon_token_budget_if_needed(messages)

    return executor._apply_token_budget(messages)


async def build_prompt_async(
    executor: CascadeExecutor,
    user_input: str,
    active_files: list[str] | None,
) -> list[ChatMessage]:
    """Build the complete prompt for the LLM (async path)."""
    messages: list[ChatMessage] = []
    isolated = uses_final_system_prompt_override(executor)

    system_prompt = executor.config.get_effective_system_prompt(
        mode_prompt=executor._mode_profile.system_prompt or None
    )
    if not isolated:
        from cortex.extensions.skills import build_skills_prompt_section

        skills_section = build_skills_prompt_section(resolve_skills(executor))
        system_prompt = append_skills_to_system_prompt(system_prompt, skills_section)

    messages.append(ChatMessage.system(system_prompt))

    if not isolated and executor.memory_manager and executor.config.memory_enabled:
        messages = executor.memory_manager.inject_into_prompt(
            messages,
            active_files=active_files,
            conversation_id=executor._trajectory.id if executor._trajectory else None,
            active_limit=executor.config.active_memory_limit,
            retrieval_query=user_input,
            retrieved_limit=min(3, executor.config.search_memory_limit),
        )

    if executor._trajectory:
        messages.extend(executor._trajectory.build_message_history())

    messages = compact_tool_results_for_llm(messages)
    if not isolated:
        executor._inject_marathon_token_budget_if_needed(messages)

    return await executor._apply_token_budget_async(messages)
