"""
Marathon token budget (token_target) — system prompt text and finish gating.

Mirrors Claude Code-style minimum token usage before allowing finish.
"""

from __future__ import annotations

from cortex.llm.message import ChatMessage, Role


TOKEN_BUDGET_SYSTEM_INSTRUCTION = (
    "When the user specifies a token target, your output token count will be shown each turn. "
    "Keep working until you approach the target — plan your work to fill it productively. "
    "The target is a hard minimum, not a suggestion. "
    "If you stop early, the system will automatically continue you."
)


def format_token_budget_status(
    *,
    target_total_tokens: int,
    used_prompt_tokens: int,
    used_completion_tokens: int,
    last_prompt_tokens: int,
    last_completion_tokens: int,
) -> str:
    """Per-turn stats appended to the system prompt when token_target is active."""
    total_used = used_prompt_tokens + used_completion_tokens
    return (
        f"[Token budget] Last turn: {last_prompt_tokens} prompt + {last_completion_tokens} "
        f"completion tokens. Session cumulative: {used_prompt_tokens} + {used_completion_tokens} "
        f"= {total_used} total. Target minimum: {target_total_tokens}."
    )


def append_marathon_budget_to_messages(
    messages: list[ChatMessage],
    *,
    target_total_tokens: int,
    used_prompt_tokens: int,
    used_completion_tokens: int,
    last_prompt_tokens: int,
    last_completion_tokens: int,
) -> None:
    """
    Inject marathon token-budget instruction + stats into the first system message.

    Mutates ``messages`` in place. Safe for string or list-shaped system content.
    """
    if target_total_tokens <= 0:
        return

    status = format_token_budget_status(
        target_total_tokens=target_total_tokens,
        used_prompt_tokens=used_prompt_tokens,
        used_completion_tokens=used_completion_tokens,
        last_prompt_tokens=last_prompt_tokens,
        last_completion_tokens=last_completion_tokens,
    )
    block = f"{TOKEN_BUDGET_SYSTEM_INSTRUCTION}\n\n{status}"

    for i, msg in enumerate(messages):
        if msg.role != Role.SYSTEM:
            continue
        content = msg.content
        if isinstance(content, str):
            msg.content = f"{content}\n\n{block}"
        elif isinstance(content, list):
            appended = False
            for part in reversed(content):
                if isinstance(part, dict) and part.get("type") == "text":
                    part["text"] = (part.get("text") or "") + "\n\n" + block
                    appended = True
                    break
            if not appended:
                content.append({"type": "text", "text": block})
        else:
            msg.content = block if content is None else f"{content}\n\n{block}"
        return

    # No system message yet — prepend one (should not happen in normal engine flow)
    messages.insert(0, ChatMessage.system(block))


def finish_blocked_user_nudge(used_total: int, target: int) -> str:
    """Exact follow-up text when finish is rejected (also emitted as a synthetic user turn)."""
    return (
        f"Your token budget is far from exhausted (Used: {used_total}, Target: {target}). "
        "Do not stop early. Please deeply explore edge cases or write more tests before finishing."
    )


