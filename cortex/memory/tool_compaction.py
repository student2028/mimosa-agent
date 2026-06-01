"""Compact oversized tool-result messages before LLM calls."""

from __future__ import annotations

from dataclasses import replace

from cortex.llm.message import ChatMessage, Role

TOOL_RESULT_CLEAR_KEEP_RECENT = 5
TOOL_RESULT_CLEAR_MAX_CHARS = 1000

_TOOL_RESULT_DISCARDED_TEMPLATE = (
    "[Result discarded to save memory. Original length: {orig_len}. "
    "If you still need this exact detailed output, please run the tool again.]"
)


def _tool_payload_char_len(content: str | list | None) -> int:
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                total += len(part.get("text") or "")
            elif isinstance(part, str):
                total += len(part)
        return total
    return len(str(content))


def compact_tool_results_for_llm(
    messages: list[ChatMessage],
    *,
    keep_recent: int = TOOL_RESULT_CLEAR_KEEP_RECENT,
    max_content_chars: int = TOOL_RESULT_CLEAR_MAX_CHARS,
) -> list[ChatMessage]:
    """Replace oversized older tool outputs with a short placeholder."""
    if not messages:
        return messages
    if keep_recent < 0:
        return messages

    tool_indices = [i for i, m in enumerate(messages) if m.role == Role.TOOL]
    if len(tool_indices) <= keep_recent:
        return messages

    protected: set[int] = set()
    if keep_recent > 0:
        protected = set(tool_indices[-keep_recent:])

    out = list(messages)
    for i in tool_indices:
        if i in protected:
            continue
        msg = out[i]
        n = _tool_payload_char_len(msg.content)
        if n <= max_content_chars:
            continue
        out[i] = replace(
            msg,
            content=_TOOL_RESULT_DISCARDED_TEMPLATE.format(orig_len=n),
        )
    return out
