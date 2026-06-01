"""
Context Compactor for infinite sessions (Phase 7).

Compresses older conversation blocks into a single summary message when the
token budget is tight — same pipeline as ``cortex.llm.context_window`` compaction, exposed
as ``compact_history`` for engine / tests.
"""
from __future__ import annotations

import logging
from typing import List, Optional

from cortex.llm.message import ChatMessage

logger = logging.getLogger(__name__)


def compact_history(
    session_id: str,
    messages: List[ChatMessage],
    llm_client,
    *,
    model: str = "",
    target_tokens: int = 2000,
) -> Optional[List[ChatMessage]]:
    """
    Summarize *old* non-recent messages into one system digest, keep system + recent tail.

    Returns a new message list on success, or None if compaction is skipped or fails.
    ``session_id`` is for logging / future persistence (checkpoint correlation).
    """
    from cortex.llm.context_window import _compact_messages_to_budget, partition_messages_for_compaction

    system_msgs, old_msgs, recent_msgs = partition_messages_for_compaction(messages)
    if not old_msgs:
        return None

    if len(messages) >= 20:
        logger.warning(
            "Context length is extreme (session=%s). Deep compaction (Phase 7)...",
            session_id or "(no id)",
        )

    summary_msg = _compact_messages_to_budget(
        old_msgs,
        llm_client,
        model=model,
        target_tokens=target_tokens,
    )
    if not summary_msg:
        return None

    new_history = system_msgs + [summary_msg] + recent_msgs
    logger.info(
        "Context compacted: %s → %s messages (session=%s).",
        len(messages),
        len(new_history),
        session_id or "(no id)",
    )
    return new_history


async def compact_history_async(
    session_id: str,
    messages: List[ChatMessage],
    llm_client,
    *,
    model: str = "",
    target_tokens: int = 2000,
) -> Optional[List[ChatMessage]]:
    """Async variant for ``truncate_messages_async`` / async engine paths."""
    from cortex.llm.context_window import _compact_messages_to_budget_async, partition_messages_for_compaction

    system_msgs, old_msgs, recent_msgs = partition_messages_for_compaction(messages)
    if not old_msgs:
        return None

    if len(messages) >= 20:
        logger.warning(
            "Context length is extreme (session=%s). Deep compaction (Phase 7, async)...",
            session_id or "(no id)",
        )

    summary_msg = await _compact_messages_to_budget_async(
        old_msgs,
        llm_client,
        model=model,
        target_tokens=target_tokens,
    )
    if not summary_msg:
        return None

    new_history = system_msgs + [summary_msg] + recent_msgs
    logger.info(
        "Context compacted: %s → %s messages (session=%s, async).",
        len(messages),
        len(new_history),
        session_id or "(no id)",
    )
    return new_history
