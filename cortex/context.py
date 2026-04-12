"""
Context management — token-aware prompt compaction & truncation.

Implements the core component and token budgeting.

Strategy:
1. Phase 1: Trim individual oversized tool outputs (ALWAYS runs)
2. Phase 2: Compact — use LLM to summarize old context into a digest (preferred)
3. Phase 3: Truncate fallback — drop oldest messages if LLM unavailable

This ensures information is *compressed*, not *lost*, whenever possible.
Similar to Claude Code's /compact feature.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from cortex.llm.message import ChatMessage

logger = logging.getLogger(__name__)


# ── Token estimation ──
# ── Tokenizer ──
try:
    import tiktoken
    _encoding = tiktoken.get_encoding("cl100k_base")  # GPT-4o / Claude compatible
    _HAS_TIKTOKEN = True
except ImportError:
    _HAS_TIKTOKEN = False


def estimate_tokens(text: str | list | None) -> int:
    """
    Count tokens using tiktoken (accurate).

    Uses cl100k_base encoding which is compatible with GPT-4o, GPT-4.1,
    Claude, and most modern models. Falls back to len//4 heuristic
    only if tiktoken is not installed.

    Handles multimodal content lists by summing text parts and adding a fixed
    overhead per image (approximated as 512 tokens for a typical image).
    """
    if not text:
        return 0
    if isinstance(text, list):
        # Multimodal content: sum text parts + estimate image tokens
        total = 0
        for part in text:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    total += estimate_tokens(part.get("text", ""))
                elif part.get("type") == "image_url":
                    total += 512  # rough token estimate per image
        return total
    if _HAS_TIKTOKEN:
        return len(_encoding.encode(text))
    return max(1, len(text) // 4)


def estimate_message_tokens(msg: "ChatMessage") -> int:
    """Estimate tokens for a single message (including role overhead)."""
    tokens = 4  # role + formatting overhead
    if msg.content:
        tokens += estimate_tokens(msg.content)
    if msg.tool_calls:
        for tc in msg.tool_calls:
            tokens += estimate_tokens(tc.function.name) + estimate_tokens(tc.function.arguments)
    if msg.name:
        tokens += estimate_tokens(msg.name)
    return tokens


def sum_tokens(messages: list["ChatMessage"]) -> int:
    """Sum token estimates for a list of messages."""
    return sum(estimate_message_tokens(m) for m in messages)


def partition_messages_for_compaction(
    messages: list["ChatMessage"],
    keep_recent: int | None = None,
) -> tuple[list["ChatMessage"], list["ChatMessage"], list["ChatMessage"]]:
    """
    Split messages into system, old non-system, and recent non-system groups.

    This lets the engine inspect the exact compaction window before older
    messages are summarized or truncated.
    """
    system_msgs: list["ChatMessage"] = []
    non_system: list["ChatMessage"] = []
    for msg in messages:
        if msg.role.value == "system":
            system_msgs.append(msg)
        else:
            non_system.append(msg)

    keep_recent = RECENT_MESSAGES_KEEP if keep_recent is None else keep_recent
    keep_recent = min(max(0, keep_recent), len(non_system))
    old_msgs = non_system[:-keep_recent] if keep_recent > 0 else non_system
    recent_msgs = non_system[-keep_recent:] if keep_recent > 0 else []
    return system_msgs, old_msgs, recent_msgs


# ── Stats ──

@dataclass
class TruncationStats:
    """Statistics from a truncation/compaction operation."""
    original_messages: int = 0
    final_messages: int = 0
    original_tokens: int = 0
    final_tokens: int = 0
    messages_dropped: int = 0
    messages_trimmed: int = 0
    compacted: bool = False     # Was LLM-based compaction used?
    compact_summary_tokens: int = 0
    token_budget: int = 0

    def __repr__(self) -> str:
        mode = "compacted" if self.compacted else "truncated"
        return (
            f"TruncationStats({mode}: msgs={self.original_messages}→{self.final_messages}, "
            f"tokens={self.original_tokens}→{self.final_tokens}/{self.token_budget}, "
            f"dropped={self.messages_dropped}, trimmed={self.messages_trimmed})"
        )


# ── Constants ──

MAX_SINGLE_TOOL_OUTPUT_TOKENS = 4000  # Max tokens for one tool output
RECENT_MESSAGES_KEEP = 10             # Recent messages always kept intact
MAX_COMPACTION_PASSES = 3             # Multi-pass summary tightening before fallback


# ── Compact prompt ──

_COMPACT_PROMPT = """You are a context compaction system. Summarize the following conversation into a concise digest that preserves ALL important information.

RULES:
1. Preserve: user requests, decisions made, files modified, key findings, error messages, important code snippets
2. Discard: verbose tool outputs, repetitive content, intermediate thinking
3. Format as a structured summary with sections
4. Be concise but comprehensive — the model will use this digest to continue the conversation
5. Include specific file paths, function names, and variable names mentioned
6. If code changes were made, note WHAT was changed and WHERE
7. Target summary length: at most about {target_tokens} tokens. If needed, compress harder instead of dropping important facts.

Output format:
## Conversation Context Summary

### User Goal
[What the user is trying to accomplish]

### Actions Taken
[Key actions and their results, in order]

### Current State
[Where things stand now — what's done, what's pending]

### Key Details
[Important specifics: file paths, configs, decisions, errors]

---
CONVERSATION TO SUMMARIZE:
{conversation}
---

Write ONLY the summary, no explanation:"""


def _messages_to_compaction_text(messages: list["ChatMessage"]) -> str:
    parts: list[str] = []
    for msg in messages:
        role = msg.role.value.upper()
        if msg.tool_calls:
            tool_names = ", ".join(tc.function.name for tc in msg.tool_calls)
            parts.append(f"[{role} TOOL_CALLS]: {tool_names}")
        if msg.content:
            per_message_limit = 500 if msg.tool_call_id else 1500
            if isinstance(msg.content, list):
                # Multimodal: extract text parts only for compaction summary
                text_parts = [p.get("text", "") for p in msg.content if isinstance(p, dict) and p.get("type") == "text"]
                raw = " ".join(text_parts)
                content = raw[:per_message_limit]
            else:
                content = msg.content[:per_message_limit]
            parts.append(f"[{role}]: {content}")
        if msg.tool_call_id:
            parts.append(f"[TOOL_CALL_ID]: {msg.tool_call_id}")

    conversation_text = "\n".join(parts)
    if len(conversation_text) > 24000:
        conversation_text = (
            conversation_text[:12000]
            + "\n...(middle omitted)...\n"
            + conversation_text[-12000:]
        )
    return conversation_text


def _extract_completion_content(result: Any) -> str | None:
    if not result:
        return None
    if hasattr(result, "message") and result.message:
        return getattr(result.message, "content", None)
    return getattr(result, "content", None)


def _summary_message(summary: str) -> "ChatMessage":
    from cortex.llm.message import ChatMessage

    return ChatMessage.system(
        f"[CONTEXT SUMMARY — The following is a summary of earlier conversation]\n\n{summary}"
    )


def _compact_messages_to_budget(
    messages: list["ChatMessage"],
    llm_client: Any,
    model: str = "",
    target_tokens: int = 2000,
) -> "ChatMessage | None":
    if not messages or not llm_client or target_tokens <= 0:
        return None

    summary_msg = compact_messages(
        messages,
        llm_client,
        model=model,
        target_tokens=target_tokens,
    )
    if not summary_msg:
        return None

    for _ in range(MAX_COMPACTION_PASSES - 1):
        if estimate_message_tokens(summary_msg) <= target_tokens:
            return summary_msg
        tightened = compact_messages(
            [summary_msg],
            llm_client,
            model=model,
            target_tokens=target_tokens,
        )
        if (
            not tightened
            or estimate_message_tokens(tightened) >= estimate_message_tokens(summary_msg)
        ):
            break
        summary_msg = tightened

    return summary_msg if estimate_message_tokens(summary_msg) <= target_tokens else None


async def _compact_messages_to_budget_async(
    messages: list["ChatMessage"],
    llm_client: Any,
    model: str = "",
    target_tokens: int = 2000,
) -> "ChatMessage | None":
    if not messages or not llm_client or target_tokens <= 0:
        return None

    summary_msg = await compact_messages_async(
        messages,
        llm_client,
        model=model,
        target_tokens=target_tokens,
    )
    if not summary_msg:
        return None

    for _ in range(MAX_COMPACTION_PASSES - 1):
        if estimate_message_tokens(summary_msg) <= target_tokens:
            return summary_msg
        tightened = await compact_messages_async(
            [summary_msg],
            llm_client,
            model=model,
            target_tokens=target_tokens,
        )
        if (
            not tightened
            or estimate_message_tokens(tightened) >= estimate_message_tokens(summary_msg)
        ):
            break
        summary_msg = tightened

    return summary_msg if estimate_message_tokens(summary_msg) <= target_tokens else None


def compact_messages(
    messages: list["ChatMessage"],
    llm_client: Any,
    model: str = "",
    target_tokens: int = 2000,
) -> "ChatMessage | None":
    """
    Use LLM to compact a list of messages into a single summary message.

    This is the core of the "compact" feature — instead of dropping old
    context, we summarize it into a concise digest that the model can
    reference in future turns.

    Args:
        messages: Messages to compact (typically old/middle messages)
        llm_client: LLM client to use for summarization
        model: Model to use
        target_tokens: Target token count for the summary

    Returns:
        A single ChatMessage containing the compact summary, or None on failure.
    """
    if not messages or not llm_client:
        return None

    conversation_text = _messages_to_compaction_text(messages)
    prompt = _COMPACT_PROMPT.format(
        conversation=conversation_text,
        target_tokens=max(64, target_tokens),
    )

    try:
        summary_msgs = [_summary_message(prompt)]
        # Replace wrapper system summary with a plain system prompt for the LLM call
        summary_msgs[0].content = prompt

        # Support both method signatures
        if hasattr(llm_client, 'complete'):
            result = llm_client.complete(summary_msgs, model=model, temperature=0.0)
        elif hasattr(llm_client, "request_chat_completion"):
            result = llm_client.request_chat_completion(
                messages=summary_msgs, model=model, temperature=0.0
            )
        elif hasattr(llm_client, 'create_chat_completion'):
            result = llm_client.create_chat_completion(
                summary_msgs, model=model, temperature=0.0
            )
        else:
            logger.warning("LLM client has no known completion method")
            return None

        summary = _extract_completion_content(result)
        if not summary:
            return None

        summary = summary.strip()

        # Verify the summary is actually shorter
        summary_tokens = estimate_tokens(summary)
        original_tokens = sum_tokens(messages)

        if summary_tokens >= original_tokens:
            logger.warning("Compact summary is not shorter than original, skipping")
            return None

        logger.info(
            f"Context compacted: {original_tokens} tokens → {summary_tokens} tokens "
            f"({len(messages)} messages → 1 summary)"
        )

        return _summary_message(summary)

    except (json.JSONDecodeError, ValueError, KeyError) as e:
        logger.warning(f"Context compaction failed: {e}")
        return None


async def compact_messages_async(
    messages: list["ChatMessage"],
    llm_client: Any,
    model: str = "",
    target_tokens: int = 2000,
) -> "ChatMessage | None":
    """
    Async variant of compact_messages for the native async executor path.
    """
    if not messages or not llm_client:
        return None

    conversation_text = _messages_to_compaction_text(messages)
    prompt = _COMPACT_PROMPT.format(
        conversation=conversation_text,
        target_tokens=max(64, target_tokens),
    )

    try:
        summary_msgs = [_summary_message(prompt)]
        summary_msgs[0].content = prompt

        if hasattr(llm_client, "request_chat_completion_async"):
            result = await llm_client.request_chat_completion_async(
                messages=summary_msgs,
                model=model,
                temperature=0.0,
            )
        elif hasattr(llm_client, "create_chat_completion_async"):
            result = await llm_client.create_chat_completion_async(
                summary_msgs,
                model=model,
                temperature=0.0,
            )
        elif hasattr(llm_client, "request_chat_completion"):
            result = await asyncio.to_thread(
                llm_client.request_chat_completion,
                summary_msgs,
                model=model,
                temperature=0.0,
            )
        elif hasattr(llm_client, "create_chat_completion"):
            result = await asyncio.to_thread(
                llm_client.create_chat_completion,
                summary_msgs,
                model=model,
                temperature=0.0,
            )
            if result and hasattr(result, "message") and result.message:
                result = result.message
        else:
            logger.warning("LLM client has no known completion method")
            return None

        summary = _extract_completion_content(result)
        if not summary:
            return None

        summary = summary.strip()
        summary_tokens = estimate_tokens(summary)
        original_tokens = sum_tokens(messages)
        if summary_tokens >= original_tokens:
            logger.warning("Compact summary is not shorter than original, skipping")
            return None

        logger.info(
            "Context compacted: %s tokens → %s tokens (%s messages → 1 summary)",
            original_tokens,
            summary_tokens,
            len(messages),
        )
        return _summary_message(summary)
    except (json.JSONDecodeError, ValueError, KeyError) as e:
        logger.warning("Context compaction failed: %s", e)
        return None


# ── Main truncation/compaction function ──

def truncate_messages(
    messages: list["ChatMessage"],
    max_tokens: int = 128000,
    max_output_tokens: int = 16384,
    max_single_output: int = MAX_SINGLE_TOOL_OUTPUT_TOKENS,
    llm_client: Any = None,
    model: str = "",
) -> tuple[list["ChatMessage"], TruncationStats]:
    """
    Smart token-aware message compaction and truncation.

    Phase 1: Trim individual oversized tool outputs (ALWAYS runs)
    Phase 2: Compact — LLM summarizes old messages into a digest (preferred)
    Phase 3: Truncate fallback — drop oldest messages if LLM unavailable

    Args:
        messages: Full message list
        max_tokens: Context window limit
        max_output_tokens: Reserved for model's response
        max_single_output: Max tokens for any single tool output
        llm_client: Optional LLM client for compaction (Phase 2)
        model: Model to use for compaction

    Returns:
        (processed_messages, stats)
    """
    from cortex.llm.message import ChatMessage, Role
    import copy

    stats = TruncationStats(
        original_messages=len(messages),
        token_budget=max_tokens,
    )

    if not messages:
        return messages, stats

    budget = max_tokens - max_output_tokens  # Threshold already applied by engine
    stats.original_tokens = sum_tokens(messages)

    # ── Phase 1: ALWAYS trim oversized individual tool outputs ──
    result = [copy.copy(m) for m in messages]

    for i, msg in enumerate(result):
        if msg.role == Role.TOOL and msg.content:
            content_tokens = estimate_tokens(msg.content)
            if content_tokens > max_single_output:
                max_chars = max_single_output * 4
                result[i] = ChatMessage(
                    role=msg.role,
                    content=msg.content[:max_chars] + "\n\n... [output truncated, too long] ...",
                    tool_call_id=msg.tool_call_id,
                    name=msg.name,
                )
                stats.messages_trimmed += 1

    current_tokens = sum_tokens(result)

    # If within budget after Phase 1, done
    if current_tokens <= budget:
        stats.final_messages = len(result)
        stats.final_tokens = current_tokens
        return result, stats

    # ── Identify system vs middle vs recent messages ──
    system_msgs, old_msgs, recent_msgs = partition_messages_for_compaction(result)

    # ── Phase 2: Compact — LLM summarizes old messages (Phase 7: compact_history) ──
    summary_budget = budget - sum_tokens(system_msgs) - sum_tokens(recent_msgs)
    if llm_client and old_msgs and summary_budget > 0:
        from cortex.memory.compactor import compact_history

        compacted = compact_history(
            "",
            result,
            llm_client,
            model=model,
            target_tokens=summary_budget,
        )
        if compacted:
            summary_msg = compacted[len(system_msgs)]
            final_tokens = sum_tokens(compacted)
            if final_tokens <= budget:
                stats.compacted = True
                stats.compact_summary_tokens = estimate_message_tokens(summary_msg)
                stats.messages_dropped = len(old_msgs)  # "dropped" = compacted into summary
                stats.final_messages = len(compacted)
                stats.final_tokens = final_tokens
                result = compacted
                logger.info(f"Context compaction: {stats}")
                return result, stats

    # ── Phase 3: Fallback truncation — drop oldest messages ──
    # (Used when LLM client is unavailable or compaction fails)
    dropped_count = 0
    while old_msgs and current_tokens > budget:
        dropped_msg = old_msgs.pop(0)
        current_tokens -= estimate_message_tokens(dropped_msg)
        dropped_count += 1

    stats.messages_dropped = dropped_count

    if dropped_count > 0:
        truncation_marker = ChatMessage.system(
            "[Context truncated — older messages removed to fit token budget. "
            "Some earlier context may be lost.]"
        )
        result = system_msgs + [truncation_marker] + old_msgs + recent_msgs
    else:
        result = system_msgs + old_msgs + recent_msgs

    # Phase 3b: If still over budget, aggressively trim tool outputs
    current_tokens = sum_tokens(result)
    if current_tokens > budget:
        aggressive_limit = max_single_output // 2
        for i, msg in enumerate(result):
            if current_tokens <= budget:
                break
            if msg.role == Role.TOOL and msg.content:
                content_tokens = estimate_tokens(msg.content)
                if content_tokens > aggressive_limit:
                    max_chars = aggressive_limit * 4
                    result[i] = ChatMessage(
                        role=msg.role,
                        content=msg.content[:max_chars] + "\n... [truncated] ...",
                        tool_call_id=msg.tool_call_id,
                        name=msg.name,
                    )
                    current_tokens -= (content_tokens - aggressive_limit)
                    stats.messages_trimmed += 1

    stats.final_messages = len(result)
    stats.final_tokens = sum_tokens(result)
    logger.info(f"Context truncation (fallback): {stats}")
    return result, stats


async def truncate_messages_async(
    messages: list["ChatMessage"],
    max_tokens: int = 128000,
    max_output_tokens: int = 16384,
    max_single_output: int = MAX_SINGLE_TOOL_OUTPUT_TOKENS,
    llm_client: Any = None,
    model: str = "",
) -> tuple[list["ChatMessage"], TruncationStats]:
    """
    Async variant of truncate_messages for the native async executor path.
    """
    from cortex.llm.message import ChatMessage, Role
    import copy

    stats = TruncationStats(
        original_messages=len(messages),
        token_budget=max_tokens,
    )

    if not messages:
        return messages, stats

    budget = max_tokens - max_output_tokens
    stats.original_tokens = sum_tokens(messages)
    result = [copy.copy(m) for m in messages]

    for i, msg in enumerate(result):
        if msg.role == Role.TOOL and msg.content:
            content_tokens = estimate_tokens(msg.content)
            if content_tokens > max_single_output:
                max_chars = max_single_output * 4
                result[i] = ChatMessage(
                    role=msg.role,
                    content=msg.content[:max_chars] + "\n\n... [output truncated, too long] ...",
                    tool_call_id=msg.tool_call_id,
                    name=msg.name,
                )
                stats.messages_trimmed += 1

    current_tokens = sum_tokens(result)
    if current_tokens <= budget:
        stats.final_messages = len(result)
        stats.final_tokens = current_tokens
        return result, stats

    system_msgs, old_msgs, recent_msgs = partition_messages_for_compaction(result)

    summary_budget = budget - sum_tokens(system_msgs) - sum_tokens(recent_msgs)
    if llm_client and old_msgs and summary_budget > 0:
        from cortex.memory.compactor import compact_history_async

        compacted = await compact_history_async(
            "",
            result,
            llm_client,
            model=model,
            target_tokens=summary_budget,
        )
        if compacted:
            summary_msg = compacted[len(system_msgs)]
            final_tokens = sum_tokens(compacted)
            if final_tokens <= budget:
                stats.compacted = True
                stats.compact_summary_tokens = estimate_message_tokens(summary_msg)
                stats.messages_dropped = len(old_msgs)
                stats.final_messages = len(compacted)
                stats.final_tokens = final_tokens
                result = compacted
                logger.info("Context compaction: %s", stats)
                return result, stats

    dropped_count = 0
    while old_msgs and current_tokens > budget:
        dropped_msg = old_msgs.pop(0)
        current_tokens -= estimate_message_tokens(dropped_msg)
        dropped_count += 1

    stats.messages_dropped = dropped_count
    if dropped_count > 0:
        truncation_marker = ChatMessage.system(
            "[Context truncated — older messages removed to fit token budget. "
            "Some earlier context may be lost.]"
        )
        result = system_msgs + [truncation_marker] + old_msgs + recent_msgs
    else:
        result = system_msgs + old_msgs + recent_msgs

    current_tokens = sum_tokens(result)
    if current_tokens > budget:
        aggressive_limit = max_single_output // 2
        for i, msg in enumerate(result):
            if current_tokens <= budget:
                break
            if msg.role == Role.TOOL and msg.content:
                content_tokens = estimate_tokens(msg.content)
                if content_tokens > aggressive_limit:
                    max_chars = aggressive_limit * 4
                    result[i] = ChatMessage(
                        role=msg.role,
                        content=msg.content[:max_chars] + "\n... [truncated] ...",
                        tool_call_id=msg.tool_call_id,
                        name=msg.name,
                    )
                    current_tokens -= (content_tokens - aggressive_limit)
                    stats.messages_trimmed += 1

    stats.final_messages = len(result)
    stats.final_tokens = sum_tokens(result)
    logger.info("Context truncation (fallback): %s", stats)
    return result, stats
