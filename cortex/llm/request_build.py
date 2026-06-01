"""Build OpenAI-compatible chat completion request kwargs."""

from __future__ import annotations

import json
import logging
from typing import Any

from cortex.llm.message import ChatMessage
from cortex.llm.sanitize import safe_json_loads_dict

logger = logging.getLogger(__name__)


def sanitize_api_messages(
    api_messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Normalize historical assistant tool calls before sending them upstream.

    Some providers, including Google's OpenAI-compatible endpoint, reject
    replayed ``assistant.tool_calls`` entries when ``function.arguments`` is
    not valid JSON. Old trajectories can contain malformed arguments when a
    model emitted extra closing tags around a tool call. Repair those cases
    into canonical JSON so a single bad historical turn does not poison the
    whole conversation.
    """
    sanitized_messages: list[dict[str, Any]] = []

    for message in api_messages:
        role = message.get("role")
        tool_calls = message.get("tool_calls")
        if role != "assistant" or not isinstance(tool_calls, list):
            sanitized_messages.append(message)
            continue

        message_copy = dict(message)
        sanitized_tool_calls: list[dict[str, Any]] = []

        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                sanitized_tool_calls.append(tool_call)
                continue

            tool_call_copy = dict(tool_call)
            function = tool_call_copy.get("function")
            if not isinstance(function, dict):
                sanitized_tool_calls.append(tool_call_copy)
                continue

            function_copy = dict(function)
            raw_args = function_copy.get("arguments")
            if isinstance(raw_args, str):
                parsed_args = safe_json_loads_dict(raw_args)
                normalized_args = json.dumps(parsed_args, ensure_ascii=False)
                if normalized_args != raw_args:
                    logger.warning(
                        "Sanitized malformed tool call arguments in assistant history "
                        "for tool %r",
                        function_copy.get("name", ""),
                    )
                    function_copy["arguments"] = normalized_args

            tool_call_copy["function"] = function_copy
            sanitized_tool_calls.append(tool_call_copy)

        message_copy["tool_calls"] = sanitized_tool_calls
        sanitized_messages.append(message_copy)

    return sanitized_messages


def build_request_kwargs(
    *,
    messages: list[ChatMessage],
    tools: list[dict] | None,
    model_name: str,
    temperature: float | None,
    max_tokens: int | None,
    extra_kwargs: dict[str, Any],
) -> tuple[list[str] | None, dict[str, Any]]:
    available_tools = None
    if tools:
        available_tools = [t["function"]["name"] for t in tools if "function" in t]

    api_messages = [m.to_dict() for m in messages]
    api_messages = sanitize_api_messages(api_messages)

    # Guard against 400 Bad Request from text-only models receiving image arrays.
    # Most modern models support vision (GPT-4o, Claude, Gemini, Kimi, Qwen-VL, etc.),
    # so we use a blacklist of known text-only models instead of a whitelist.
    _text_only_keywords = ["gpt-3.5", "gpt-4-base", "text-davinci", "babbage", "ada"]
    is_text_only = any(k in model_name.lower() for k in _text_only_keywords)
    if is_text_only:
        for m in api_messages:
            content = m.get("content")
            if isinstance(content, list):
                # Extract only text parts and flatten to string
                m["content"] = "\n".join(
                    str(p.get("text", "")) for p in content if p.get("type") == "text"
                ).strip()

    request_kwargs: dict[str, Any] = {
        "model": model_name,
        "messages": api_messages,
    }
    if tools:
        request_kwargs["tools"] = tools
        request_kwargs["tool_choice"] = "auto"
    if temperature is not None:
        request_kwargs["temperature"] = temperature
    if max_tokens is not None:
        request_kwargs["max_tokens"] = max_tokens
    request_kwargs.update(extra_kwargs)
    return available_tools, request_kwargs
