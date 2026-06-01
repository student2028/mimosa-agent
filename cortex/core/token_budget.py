"""Context window budgeting and pre-compaction memory flush."""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING

from cortex.llm.message import ChatMessage

if TYPE_CHECKING:
    from cortex.core.engine import CascadeExecutor

logger = logging.getLogger(__name__)


def should_flush_memories_before_compaction(
    executor: CascadeExecutor,
    messages: list[ChatMessage],
    max_tokens: int,
    max_output_tokens: int,
) -> bool:
    if not executor.memory_manager or not executor.config.memory_enabled:
        return False
    if not executor.config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES"):
        return False

    from cortex.llm.context_window import sum_tokens

    budget = max_tokens - max_output_tokens
    if sum_tokens(messages) <= budget:
        return False

    flush_text = build_compaction_flush_text(messages)
    if not flush_text:
        return False

    fingerprint = hashlib.sha1(flush_text.encode("utf-8")).hexdigest()
    if fingerprint == executor._last_compaction_flush_fingerprint:
        return False

    executor._last_compaction_flush_fingerprint = fingerprint
    return True


def build_compaction_flush_text(messages: list[ChatMessage]) -> str:
    from cortex.llm.context_window import partition_messages_for_compaction

    _, old_msgs, _ = partition_messages_for_compaction(messages)
    if not old_msgs:
        return ""

    parts: list[str] = []
    for msg in old_msgs:
        role = msg.role.value.capitalize()
        if msg.tool_calls:
            tool_names = ", ".join(tc.function.name for tc in msg.tool_calls)
            parts.append(f"{role} tool calls: {tool_names}")
        if msg.content:
            limit = 500 if msg.tool_call_id else 1200
            if isinstance(msg.content, list):
                text_parts = [
                    p.get("text", "")
                    for p in msg.content
                    if isinstance(p, dict) and p.get("type") == "text"
                ]
                raw = " ".join(text_parts)
                parts.append(f"{role}: {raw[:limit]}")
            else:
                parts.append(f"{role}: {msg.content[:limit]}")
        if msg.tool_call_id:
            parts.append(f"Tool result for {msg.tool_call_id}")

    return "\n".join(parts)


def maybe_flush_memories_before_compaction(
    executor: CascadeExecutor,
    messages: list[ChatMessage],
    *,
    max_tokens: int,
    max_output_tokens: int,
) -> None:
    if not should_flush_memories_before_compaction(
        executor, messages, max_tokens, max_output_tokens
    ):
        return

    flush_text = build_compaction_flush_text(messages)
    if not flush_text:
        return

    try:
        executor.memory_manager.auto_summarize_conversation(
            conversation_text=flush_text,
            llm_client=executor._get_utility_llm_client(),
            model=executor.config.effective_utility_model,
            conversation_id=executor._trajectory.id if executor._trajectory else None,
            min_length=executor.config.auto_memory_min_conversation_chars,
            max_input_chars=executor.config.auto_memory_max_input_chars,
            max_items=executor.config.auto_memory_max_items,
        )
    except Exception as e:
        logger.warning("Pre-compaction memory flush failed (non-fatal): %s", e)


async def maybe_flush_memories_before_compaction_async(
    executor: CascadeExecutor,
    messages: list[ChatMessage],
    *,
    max_tokens: int,
    max_output_tokens: int,
) -> None:
    if not should_flush_memories_before_compaction(
        executor, messages, max_tokens, max_output_tokens
    ):
        return

    flush_text = build_compaction_flush_text(messages)
    if not flush_text:
        return

    try:
        await executor.memory_manager.auto_summarize_conversation_async(
            conversation_text=flush_text,
            llm_client=executor._get_utility_llm_client(),
            model=executor.config.effective_utility_model,
            conversation_id=executor._trajectory.id if executor._trajectory else None,
            min_length=executor.config.auto_memory_min_conversation_chars,
            max_input_chars=executor.config.auto_memory_max_input_chars,
            max_items=executor.config.auto_memory_max_items,
        )
    except Exception as e:
        logger.warning("Pre-compaction memory flush failed (non-fatal): %s", e)


def apply_token_budget(
    executor: CascadeExecutor,
    messages: list[ChatMessage],
) -> list[ChatMessage]:
    from cortex.llm.context_window import truncate_messages
    from cortex.llm.models import get_model_context_window

    max_ctx = executor.config.prompt.max_context_tokens
    max_out = executor.config.prompt.max_output_tokens
    if max_ctx == 0 or max_out == 0:
        model_ctx, model_out = get_model_context_window(executor.config.model)
        if max_ctx == 0:
            max_ctx = model_ctx
        if max_out == 0:
            max_out = model_out

    threshold = executor.config.prompt.compact_threshold
    effective_budget = int(max_ctx * threshold)
    maybe_flush_memories_before_compaction(
        executor,
        messages,
        max_tokens=effective_budget,
        max_output_tokens=max_out,
    )

    truncated, stats = truncate_messages(
        messages,
        max_tokens=effective_budget,
        max_output_tokens=max_out,
        llm_client=executor._get_utility_llm_client(),
        model=executor.config.effective_utility_model,
    )

    if stats.compacted:
        logger.info(
            "Context compacted (%s, window=%s, threshold=%.0f%%): %s→%s tokens",
            executor.config.model,
            max_ctx,
            threshold * 100,
            stats.original_tokens,
            stats.final_tokens,
        )
    elif stats.messages_dropped > 0 or stats.messages_trimmed > 0:
        logger.info(
            "Context truncated (fallback): %s→%s tokens",
            stats.original_tokens,
            stats.final_tokens,
        )

    return truncated


async def apply_token_budget_async(
    executor: CascadeExecutor,
    messages: list[ChatMessage],
) -> list[ChatMessage]:
    from cortex.llm.context_window import truncate_messages_async
    from cortex.llm.models import get_model_context_window

    max_ctx = executor.config.prompt.max_context_tokens
    max_out = executor.config.prompt.max_output_tokens
    if max_ctx == 0 or max_out == 0:
        model_ctx, model_out = get_model_context_window(executor.config.model)
        if max_ctx == 0:
            max_ctx = model_ctx
        if max_out == 0:
            max_out = model_out

    threshold = executor.config.prompt.compact_threshold
    effective_budget = int(max_ctx * threshold)
    await maybe_flush_memories_before_compaction_async(
        executor,
        messages,
        max_tokens=effective_budget,
        max_output_tokens=max_out,
    )

    truncated, stats = await truncate_messages_async(
        messages,
        max_tokens=effective_budget,
        max_output_tokens=max_out,
        llm_client=executor._get_utility_llm_client(),
        model=executor.config.effective_utility_model,
    )

    if stats.compacted:
        logger.info(
            "Context compacted (%s, window=%s, threshold=%.0f%%): %s→%s tokens",
            executor.config.model,
            max_ctx,
            threshold * 100,
            stats.original_tokens,
            stats.final_tokens,
        )
    elif stats.messages_dropped > 0 or stats.messages_trimmed > 0:
        logger.info(
            "Context truncated (fallback): %s→%s tokens",
            stats.original_tokens,
            stats.final_tokens,
        )

    return truncated
