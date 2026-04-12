"""
LLM Client — OpenAI-compatible chat completion client.

The original core engine uses the openai python client to communicate
with inference servers. This Python version wraps the openai Python SDK
and adds support for:
  - Streaming responses
  - Tool call parsing (native OpenAI + Hermes XML fallback)
  - Multi-provider routing via api_base override
  - Token counting helpers
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re

from cortex.llm.sanitize import safe_json_loads, safe_json_loads_dict
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Generator

from cortex.llm.message import ChatMessage, FunctionCall, Role, ToolCall
from cortex.llm.models import ModelInfo, ModelProvider, get_model_registry

logger = logging.getLogger(__name__)


_EMBEDDED_REASONING_TAGS: dict[str, str] = {
    "<thought>": "</thought>",
    "<think>": "</think>",
}
_EMBEDDED_REASONING_MAX_OPEN = max(len(tag) for tag in _EMBEDDED_REASONING_TAGS)
_EMBEDDED_REASONING_MAX_CLOSE = max(len(tag) for tag in _EMBEDDED_REASONING_TAGS.values())


class EmbeddedReasoningTagParser:
    """Split `<thought>/<think>` blocks out of assistant text streams."""

    def __init__(self) -> None:
        self._buffer = ""
        self._in_reasoning = False
        self._close_tag = ""

    def feed(self, text: str) -> list[tuple[str, str]]:
        if not text:
            return []
        self._buffer += text
        return self._drain(final=False)

    def flush(self) -> list[tuple[str, str]]:
        return self._drain(final=True)

    def _drain(self, *, final: bool) -> list[tuple[str, str]]:
        events: list[tuple[str, str]] = []

        while self._buffer:
            lower_buffer = self._buffer.lower()

            if not self._in_reasoning:
                next_open = min(
                    ((lower_buffer.find(open_tag), open_tag) for open_tag in _EMBEDDED_REASONING_TAGS if lower_buffer.find(open_tag) != -1),
                    default=None,
                    key=lambda item: item[0],
                )
                if next_open is None:
                    if not final and len(self._buffer) < _EMBEDDED_REASONING_MAX_OPEN:
                        break
                    if not final:
                        emit = self._buffer[:-(_EMBEDDED_REASONING_MAX_OPEN - 1)]
                        self._buffer = self._buffer[-(_EMBEDDED_REASONING_MAX_OPEN - 1):]
                    else:
                        emit = self._buffer
                        self._buffer = ""
                    if emit:
                        events.append(("content", emit))
                    break

                idx, open_tag = next_open
                if idx > 0:
                    events.append(("content", self._buffer[:idx]))
                self._buffer = self._buffer[idx + len(open_tag):]
                self._in_reasoning = True
                self._close_tag = _EMBEDDED_REASONING_TAGS[open_tag]
                continue

            close_idx = lower_buffer.find(self._close_tag)
            if close_idx == -1:
                if not final and len(self._buffer) < _EMBEDDED_REASONING_MAX_CLOSE:
                    break
                if not final:
                    emit = self._buffer[:-(_EMBEDDED_REASONING_MAX_CLOSE - 1)]
                    self._buffer = self._buffer[-(_EMBEDDED_REASONING_MAX_CLOSE - 1):]
                else:
                    emit = self._buffer
                    self._buffer = ""
                if emit:
                    events.append(("thinking", emit))
                break

            if close_idx > 0:
                events.append(("thinking", self._buffer[:close_idx]))
            self._buffer = self._buffer[close_idx + len(self._close_tag):]
            self._in_reasoning = False
            self._close_tag = ""

        return events


class RetryableLLMError(RuntimeError):
    """Raised when an LLM request failed in a way that is safe to retry."""


@dataclass
class CompletionUsage:
    """Token usage info from a completion."""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass
class CompletionResult:
    """Result from a chat completion call."""
    message: ChatMessage
    usage: CompletionUsage = field(default_factory=CompletionUsage)
    model: str = ""
    finish_reason: str | None = None
    latency_ms: float = 0.0

    @property
    def has_tool_calls(self) -> bool:
        return self.message.has_tool_calls()


class HermesToolCallParser:
    """
    Parse Hermes-style tool calls from plain text responses.

    Some models (Hermes/Mistral) emit tool calls in a special text format:
      [TOOL_CALLS][{"name": "...", "arguments": {...}}]

    The original binary has `tool_parsers.hermesToolCall` for this.
    """

    HERMES_PATTERN = re.compile(
        r'\[TOOL_CALLS\]\s*(\[.*\])', re.DOTALL
    )

    @classmethod
    def parse(cls, text: str) -> list[ToolCall] | None:
        """Try to parse Hermes-format tool calls from text. Returns None if not found."""
        match = cls.HERMES_PATTERN.search(text)
        if not match:
            return None
        try:
            calls_data = safe_json_loads(match.group(1))
            if not isinstance(calls_data, list):
                return None
            result = []
            for call in calls_data:
                args = call.get("arguments", {})
                if isinstance(args, dict):
                    args = json.dumps(args, ensure_ascii=False)
                result.append(ToolCall.create(call["name"], args))
            return result
        except (KeyError, TypeError):
            return None


class XMLToolCallParser:
    """
    Parse XML-style tool calls embedded in text.

    The original binary parses tags like:
      <replace_file_content>...</replace_file_content>
      <function=tool_name>{"arg": "val"}</function>

    This handles the <function=name> format.
    """

    FUNC_PATTERN = re.compile(
        r'<function=([^>]+)>(.*?)</function>', re.DOTALL
    )

    @classmethod
    def parse(cls, text: str) -> list[ToolCall] | None:
        """Try to parse XML function calls from text."""
        matches = cls.FUNC_PATTERN.findall(text)
        if not matches:
            return None
        result = []
        for name, args_str in matches:
            args = safe_json_loads(args_str.strip())
            if isinstance(args, dict):
                result.append(ToolCall.create(name, args))
            else:
                result.append(ToolCall.create(name, args_str.strip()))
        return result


class JsonCodeBlockParser:
    """
    Parse JSON-based tool calls from text content.

    Some models (DeepSeek V3, Qwen, etc.) emit tool calls as JSON objects
    in content text rather than using native tool_calls. Handles formats:

    1. JSON code block: ```json\n{"name": "run_command", "parameters": {...}}\n```
    2. Bare JSON object with "name" key: {"name": "run_command", "parameters": {...}}
    3. Markdown bold + JSON: **run_command**\n```json\n{...}\n```
    """

    # Match ```json ... ``` code blocks containing tool call objects
    CODE_BLOCK_PATTERN = re.compile(
        r'```(?:json)?\s*\n?\s*(\{[^`]*?"(?:name|CommandLine|AbsolutePath|TargetFile|Query|DirectoryPath)"[^`]*?\})\s*\n?```',
        re.DOTALL
    )

    # Match bare JSON objects that look like tool calls: {"name": "...", "parameters": {...}}
    BARE_JSON_PATTERN = re.compile(
        r'\{\s*"name"\s*:\s*"([^"]+)"\s*,\s*"(?:parameters|arguments)"\s*:\s*(\{.*?\})\s*\}',
        re.DOTALL
    )

    @classmethod
    def parse(cls, text: str, available_tools: list[str] | None = None) -> list[ToolCall] | None:
        """
        Try to parse JSON tool call objects from text content.
        Returns None if no tool calls found.
        """
        results = []

        # Strategy 1: Look for ```json code blocks with tool call structure
        for match in cls.CODE_BLOCK_PATTERN.finditer(text):
            json_str = match.group(1)
            parsed = cls._try_parse_tool_json(json_str, available_tools)
            if parsed:
                results.extend(parsed)

        if results:
            return results

        # Strategy 2: Look for bare {"name": "...", "parameters": {...}} objects
        for match in cls.BARE_JSON_PATTERN.finditer(text):
            name = match.group(1)
            args_str = match.group(2)
            if available_tools and name not in available_tools:
                continue
            args = safe_json_loads(args_str)
            if isinstance(args, dict):
                results.append(ToolCall.create(name, args))

        return results if results else None

    @classmethod
    def _try_parse_tool_json(cls, json_str: str, available_tools: list[str] | None) -> list[ToolCall] | None:
        """Try to parse a JSON string as a tool call (with sanitization)."""
        data = safe_json_loads(json_str)
        if data is None:
            return None

        if not isinstance(data, dict):
            return None

        # Format: {"name": "tool_name", "parameters": {...}}
        if "name" in data:
            name = data["name"]
            if available_tools and name not in available_tools:
                return None
            args = data.get("parameters") or data.get("arguments") or {}
            return [ToolCall.create(name, args)]

        # Format: {"CommandLine": "...", "Cwd": "..."} — raw arguments
        # Check if any key matches a known tool parameter pattern
        if available_tools:
            for tool_name in available_tools:
                # Heuristic: check known parameter keys
                param_map = {
                    "run_command": "CommandLine",
                    "view_file": "AbsolutePath",
                    "write_to_file": "TargetFile",
                    "grep_search": "Query",
                    "list_directory": "DirectoryPath",
                    "find": "SearchDirectory",
                    "search_web": "Query",
                    "read_url_content": "Url",
                    "replace_file_content": "TargetFile",
                }
                key = param_map.get(tool_name)
                if key and key in data:
                    return [ToolCall.create(tool_name, data)]

        return None


class LLMClient:
    """
    Unified LLM client with OpenAI-compatible interface.

    Implements the core component calling flow:
    1. Build messages array with system prompt + history + tools
    2. Call chat completion API (streaming or non-streaming)
    3. Parse tool calls from response (native or text-based fallback)

    Supports multiple providers via api_base routing.
    """

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
        default_model: str | None = None,
        timeout: float = 120.0,
        max_retries: int = 2,
        retry_base_delay: float = 0.5,
        retry_max_delay: float = 4.0,
    ) -> None:
        self.api_key = api_key
        self.api_base = api_base
        self.default_model = default_model
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.retry_base_delay = max(0.0, retry_base_delay)
        self.retry_max_delay = max(self.retry_base_delay, retry_max_delay)
        self._client = None
        self._async_client = None

    @staticmethod
    def _merge_reasoning_content(
        existing_reasoning: str | None,
        added_reasoning: str | None,
    ) -> str | None:
        parts = [part.strip() for part in (existing_reasoning, added_reasoning) if isinstance(part, str) and part.strip()]
        if not parts:
            return None
        return "\n\n".join(parts)

    @staticmethod
    def _strip_embedded_reasoning_tags(
        content: str | None,
        existing_reasoning: str | None = None,
    ) -> tuple[str | None, str | None]:
        if not isinstance(content, str) or not content:
            return content, existing_reasoning
        parser = EmbeddedReasoningTagParser()
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        for kind, chunk in parser.feed(content):
            if kind == "thinking":
                reasoning_parts.append(chunk)
            else:
                content_parts.append(chunk)
        for kind, chunk in parser.flush():
            if kind == "thinking":
                reasoning_parts.append(chunk)
            else:
                content_parts.append(chunk)

        cleaned_content = "".join(content_parts).strip() or None
        added_reasoning = "".join(reasoning_parts).strip() or None
        return cleaned_content, LLMClient._merge_reasoning_content(existing_reasoning, added_reasoning)

    def _get_client(self):
        """Lazy-initialize the OpenAI client."""
        if self._client is None:
            import openai
            kwargs: dict[str, Any] = {}
            if self.api_key:
                kwargs["api_key"] = self.api_key
            if self.api_base:
                kwargs["base_url"] = self.api_base
            if self.timeout:
                kwargs["timeout"] = self.timeout
            self._client = openai.OpenAI(**kwargs)
        return self._client

    def _get_async_client(self):
        """Lazy-initialize the async OpenAI client."""
        if self._async_client is None:
            import openai
            kwargs: dict[str, Any] = {}
            if self.api_key:
                kwargs["api_key"] = self.api_key
            if self.api_base:
                kwargs["base_url"] = self.api_base
            if self.timeout:
                kwargs["timeout"] = self.timeout
            self._async_client = openai.AsyncOpenAI(**kwargs)
        return self._async_client

    def create_chat_completion(
        self,
        messages: list[ChatMessage],
        tools: list[dict] | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        stream: bool = False,
        stream_handler: Callable[[str, Any], None] | None = None,
        **kwargs,
    ) -> CompletionResult:
        """
        Create a chat completion.

        This is the core LLM call matching the core engine's
        GetStreamingModelAPITextCompletion / GetChatCompletions flow.
        """
        model_name = model or self.default_model or "gpt-4o"
        available_tools, request_kwargs = self._build_request_kwargs(
            messages=messages,
            tools=tools,
            model_name=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            extra_kwargs=kwargs,
        )

        start_time = time.time()

        def _attempt() -> CompletionResult:
            client = self._get_client()
            if stream:
                return self._handle_streaming(
                    client, request_kwargs, start_time, available_tools, stream_handler
                )
            return self._handle_non_streaming(
                client, request_kwargs, start_time, available_tools
            )

        return self._with_retry_sync(_attempt, model_name=model_name, stream=stream)

    def request_chat_completion(
        self,
        messages: list[ChatMessage],
        tools: list[dict] | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        stream: bool = False,
        stream_handler: Callable[[str, Any], None] | None = None,
        **kwargs,
    ) -> CompletionResult:
        """
        Unified sync entrypoint that guarantees retry behavior even when a test
        double or subclass overrides `create_chat_completion()`.
        """
        if type(self).create_chat_completion is LLMClient.create_chat_completion:
            return self.create_chat_completion(
                messages=messages,
                tools=tools,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=stream,
                stream_handler=stream_handler,
                **kwargs,
            )

        model_name = model or self.default_model or "gpt-4o"

        def _attempt() -> CompletionResult:
            return self.create_chat_completion(
                messages=messages,
                tools=tools,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=stream,
                stream_handler=stream_handler,
                **kwargs,
            )

        return self._with_retry_sync(_attempt, model_name=model_name, stream=stream)

    async def create_chat_completion_async(
        self,
        messages: list[ChatMessage],
        tools: list[dict] | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        stream: bool = False,
        stream_handler: Callable[[str, Any], None] | None = None,
        **kwargs,
    ) -> CompletionResult:
        """
        Async chat completion path used by the native async executor/server.

        If a subclass overrides only the synchronous API (e.g. tests), fall back
        to calling that override in a worker thread for compatibility.
        """
        model_name = model or self.default_model or "gpt-4o"
        available_tools, request_kwargs = self._build_request_kwargs(
            messages=messages,
            tools=tools,
            model_name=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            extra_kwargs=kwargs,
        )

        start_time = time.time()

        async def _attempt_async() -> CompletionResult:
            if type(self).create_chat_completion is not LLMClient.create_chat_completion:
                return await asyncio.to_thread(
                    self.create_chat_completion,
                    messages=messages,
                    tools=tools,
                    model=model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    stream=stream,
                    stream_handler=stream_handler,
                    **kwargs,
                )

            client = self._get_async_client()
            if stream:
                return await self._handle_streaming_async(
                    client, request_kwargs, start_time, available_tools, stream_handler
                )
            return await self._handle_non_streaming_async(
                client, request_kwargs, start_time, available_tools
            )

        return await self._with_retry_async(
            _attempt_async, model_name=model_name, stream=stream
        )

    async def request_chat_completion_async(
        self,
        messages: list[ChatMessage],
        tools: list[dict] | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        stream: bool = False,
        stream_handler: Callable[[str, Any], None] | None = None,
        **kwargs,
    ) -> CompletionResult:
        """Unified async entrypoint that guarantees retry behavior."""
        return await self.create_chat_completion_async(
            messages=messages,
            tools=tools,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=stream,
            stream_handler=stream_handler,
            **kwargs,
        )

    def _with_retry_sync(
        self,
        operation: Callable[[], CompletionResult],
        *,
        model_name: str,
        stream: bool,
    ) -> CompletionResult:
        last_error: Exception | None = None
        max_attempts = self.max_retries + 1

        for attempt in range(1, max_attempts + 1):
            try:
                return operation()
            except Exception as e:
                last_error = e
                if attempt >= max_attempts or not self._should_retry_error(e):
                    raise

                delay = self._retry_delay(attempt)
                logger.warning(
                    "Retrying LLM call for model '%s' after error (%s/%s, stream=%s, delay=%.2fs): %s",
                    model_name,
                    attempt,
                    max_attempts,
                    stream,
                    delay,
                    self._format_error(e),
                )
                time.sleep(delay)

        assert last_error is not None
        raise last_error

    async def _with_retry_async(
        self,
        operation: Callable[[], Any],
        *,
        model_name: str,
        stream: bool,
    ) -> CompletionResult:
        last_error: Exception | None = None
        max_attempts = self.max_retries + 1

        for attempt in range(1, max_attempts + 1):
            try:
                return await operation()
            except Exception as e:
                last_error = e
                if attempt >= max_attempts or not self._should_retry_error(e):
                    raise

                delay = self._retry_delay(attempt)
                logger.warning(
                    "Retrying async LLM call for model '%s' after error (%s/%s, stream=%s, delay=%.2fs): %s",
                    model_name,
                    attempt,
                    max_attempts,
                    stream,
                    delay,
                    self._format_error(e),
                )
                await asyncio.sleep(delay)

        assert last_error is not None
        raise last_error

    def _retry_delay(self, attempt: int) -> float:
        base = self.retry_base_delay * (2 ** max(0, attempt - 1))
        capped = min(base, self.retry_max_delay)
        jitter = capped * random.uniform(0.1, 0.3)
        return capped + jitter

    def _should_retry_error(self, error: Exception) -> bool:
        if isinstance(error, RetryableLLMError):
            return True

        status_code = getattr(error, "status_code", None)
        if status_code is None:
            response = getattr(error, "response", None)
            status_code = getattr(response, "status_code", None)

        if status_code is not None:
            if status_code in (408, 409, 425, 429):
                return True
            if status_code >= 500:
                return True
            if status_code in (400, 401, 403, 404, 422):
                return False

        retryable_names = {
            "APITimeoutError",
            "APIConnectionError",
            "RateLimitError",
            "InternalServerError",
        }
        fatal_names = {
            "AuthenticationError",
            "PermissionDeniedError",
            "BadRequestError",
            "NotFoundError",
            "UnprocessableEntityError",
        }
        error_name = type(error).__name__
        if error_name in retryable_names:
            return True
        if error_name in fatal_names:
            return False

        if isinstance(error, (TimeoutError, ConnectionError, OSError)):
            return True

        return False

    @staticmethod
    def _format_error(error: Exception) -> str:
        name = type(error).__name__
        return f"{name}: {error}"

    def _sanitize_api_messages(
        self,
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

    def _build_request_kwargs(
        self,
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
        api_messages = self._sanitize_api_messages(api_messages)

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
                    m["content"] = "\n".join(str(p.get("text", "")) for p in content if p.get("type") == "text").strip()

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

    def _handle_non_streaming(
        self, client, request_kwargs: dict, start_time: float,
        available_tools: list[str] | None = None,
    ) -> CompletionResult:
        """Handle non-streaming completion."""
        response = client.chat.completions.create(**request_kwargs)
        latency = (time.time() - start_time) * 1000

        choice = response.choices[0]
        msg = choice.message

        # Parse tool calls
        tool_calls = None
        if msg.tool_calls:
            tool_calls = [
                ToolCall(
                    id=tc.id,
                    type=tc.type,
                    function=FunctionCall(
                        name=tc.function.name,
                        arguments=tc.function.arguments,
                    ),
                )
                for tc in msg.tool_calls
            ]

        # If no native tool calls, try text-based parsing (3 fallbacks)
        content = msg.content or ""
        if not tool_calls and content:
            # Fallback 1: Hermes format [TOOL_CALLS][...]
            tool_calls = HermesToolCallParser.parse(content)
            if tool_calls:
                content = ""
            else:
                # Fallback 2: XML format <function=name>...</function>
                tool_calls = XMLToolCallParser.parse(content)
                if tool_calls:
                    content = ""
                else:
                    # Fallback 3: JSON code blocks (DeepSeek V3, Qwen, etc.)
                    tool_calls = JsonCodeBlockParser.parse(content, available_tools)
                    if tool_calls:
                        logger.info(f"Parsed {len(tool_calls)} tool calls from JSON code block fallback")
                        content = ""

        # Extract reasoning_content for thinking models (Kimi-K2.5, DeepSeek-R1, etc.)
        reasoning_content = getattr(msg, 'reasoning_content', None)
        content, reasoning_content = self._strip_embedded_reasoning_tags(content, reasoning_content)

        message = ChatMessage.assistant(
            content=content or None,
            tool_calls=tool_calls,
            reasoning_content=reasoning_content,
        )

        usage = CompletionUsage()
        if response.usage:
            usage = CompletionUsage(
                prompt_tokens=response.usage.prompt_tokens,
                completion_tokens=response.usage.completion_tokens,
                total_tokens=response.usage.total_tokens,
            )

        return CompletionResult(
            message=message,
            usage=usage,
            model=response.model,
            finish_reason=choice.finish_reason,
            latency_ms=latency,
        )

    async def _handle_non_streaming_async(
        self, client, request_kwargs: dict, start_time: float,
        available_tools: list[str] | None = None,
    ) -> CompletionResult:
        """Handle non-streaming completion with AsyncOpenAI."""
        response = await client.chat.completions.create(**request_kwargs)
        latency = (time.time() - start_time) * 1000

        choice = response.choices[0]
        msg = choice.message

        tool_calls = None
        if msg.tool_calls:
            tool_calls = [
                ToolCall(
                    id=tc.id,
                    type=tc.type,
                    function=FunctionCall(
                        name=tc.function.name,
                        arguments=tc.function.arguments,
                    ),
                )
                for tc in msg.tool_calls
            ]

        content = msg.content or ""
        if not tool_calls and content:
            tool_calls = HermesToolCallParser.parse(content)
            if tool_calls:
                content = ""
            else:
                tool_calls = XMLToolCallParser.parse(content)
                if tool_calls:
                    content = ""
                else:
                    tool_calls = JsonCodeBlockParser.parse(content, available_tools)
                    if tool_calls:
                        logger.info(
                            "Parsed %s tool calls from JSON code block fallback",
                            len(tool_calls),
                        )
                        content = ""

        reasoning_content = getattr(msg, "reasoning_content", None)
        content, reasoning_content = self._strip_embedded_reasoning_tags(content, reasoning_content)
        message = ChatMessage.assistant(
            content=content or None,
            tool_calls=tool_calls,
            reasoning_content=reasoning_content,
        )

        usage = CompletionUsage()
        if response.usage:
            usage = CompletionUsage(
                prompt_tokens=response.usage.prompt_tokens,
                completion_tokens=response.usage.completion_tokens,
                total_tokens=response.usage.total_tokens,
            )

        return CompletionResult(
            message=message,
            usage=usage,
            model=response.model,
            finish_reason=choice.finish_reason,
            latency_ms=latency,
        )

    def _handle_streaming(
        self, client, request_kwargs: dict, start_time: float,
        available_tools: list[str] | None = None,
        stream_handler: Callable[[str, Any], None] | None = None,
    ) -> CompletionResult:
        """
        Handle streaming completion.

        Accumulates chunks into a final CompletionResult.
        The core engine does this via streaming gRPC/SSE responses.
        """
        request_kwargs["stream"] = True
        stream = client.chat.completions.create(**request_kwargs)

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls_map: dict[int, dict] = {}  # index -> {id, type, function: {name, arguments}}
        finish_reason = None
        model_name = ""
        reasoning_tag_parser = EmbeddedReasoningTagParser()

        try:
            for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if chunk.choices[0].finish_reason:
                    finish_reason = chunk.choices[0].finish_reason
                if chunk.model:
                    model_name = chunk.model

                # Accumulate content
                if delta.content:
                    for event_type, event_text in reasoning_tag_parser.feed(delta.content):
                        if event_type == "thinking":
                            reasoning_parts.append(event_text)
                            if stream_handler:
                                stream_handler("thinking", event_text)
                        else:
                            content_parts.append(event_text)
                            if stream_handler:
                                stream_handler("content", event_text)

                # Accumulate reasoning_content for thinking models
                rc = getattr(delta, 'reasoning_content', None)
                if rc:
                    reasoning_parts.append(rc)
                    if stream_handler:
                        stream_handler("thinking", rc)

                # Accumulate tool calls
                if delta.tool_calls:
                    for tc_delta in delta.tool_calls:
                        idx = tc_delta.index
                        if idx not in tool_calls_map:
                            tool_calls_map[idx] = {
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            }
                        entry = tool_calls_map[idx]
                        if tc_delta.id:
                            entry["id"] = tc_delta.id
                        if tc_delta.type:
                            entry["type"] = tc_delta.type
                        if tc_delta.function:
                            if tc_delta.function.name:
                                entry["function"]["name"] += tc_delta.function.name
                            if tc_delta.function.arguments:
                                entry["function"]["arguments"] += tc_delta.function.arguments
        except Exception as e:
            if not content_parts and not reasoning_parts and not tool_calls_map:
                raise RetryableLLMError(f"streaming failed before output: {e}") from e
            logger.warning(f"Streaming interrupted ({e}), returning partial content ({len(content_parts)} chunks)")
            finish_reason = "error"

        for event_type, event_text in reasoning_tag_parser.flush():
            if event_type == "thinking":
                reasoning_parts.append(event_text)
                if stream_handler:
                    stream_handler("thinking", event_text)
            else:
                content_parts.append(event_text)
                if stream_handler:
                    stream_handler("content", event_text)

        latency = (time.time() - start_time) * 1000
        content = "".join(content_parts)
        tool_calls = None
        reasoning_content = None

        try:
            reasoning_content = "".join(reasoning_parts) if reasoning_parts else None

            # Build tool calls from native API response
            if tool_calls_map:
                tool_calls = [
                    ToolCall.from_dict(tool_calls_map[idx])
                    for idx in sorted(tool_calls_map.keys())
                ]

            # Fallback text-based tool call parsing (3 fallbacks)
            if not tool_calls and content:
                parsed = HermesToolCallParser.parse(content)
                if parsed:
                    tool_calls = parsed
                    content = ""
                else:
                    parsed = XMLToolCallParser.parse(content)
                    if parsed:
                        tool_calls = parsed
                        content = ""
                    else:
                        parsed = JsonCodeBlockParser.parse(content, available_tools)
                        if parsed:
                            logger.info(f"Parsed {len(parsed)} tool calls from JSON code block fallback (streaming)")
                            tool_calls = parsed
                            content = ""
        except (ValueError, KeyError, TypeError) as e:
            # Graceful degradation: if tool parsing fails, still return the text
            logger.warning(f"Post-streaming tool parsing failed (non-fatal): {e}")
            tool_calls = None

        content, reasoning_content = self._strip_embedded_reasoning_tags(content, reasoning_content)
        message = ChatMessage.assistant(
            content=content or None,
            tool_calls=tool_calls,
            reasoning_content=reasoning_content,
        )

        return CompletionResult(
            message=message,
            usage=CompletionUsage(),
            model=model_name,
            finish_reason=finish_reason,
            latency_ms=latency,
        )

    async def _handle_streaming_async(
        self, client, request_kwargs: dict, start_time: float,
        available_tools: list[str] | None = None,
        stream_handler: Callable[[str, Any], None] | None = None,
    ) -> CompletionResult:
        """Handle streaming completion with AsyncOpenAI."""
        request_kwargs["stream"] = True
        stream = await client.chat.completions.create(**request_kwargs)

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls_map: dict[Any, Any] = {}
        finish_reason = None
        model_name = ""
        reasoning_tag_parser = EmbeddedReasoningTagParser()

        try:
            async for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if chunk.choices[0].finish_reason:
                    finish_reason = chunk.choices[0].finish_reason
                if chunk.model:
                    model_name = chunk.model

                if delta.content:
                    for event_type, event_text in reasoning_tag_parser.feed(delta.content):
                        if event_type == "thinking":
                            reasoning_parts.append(event_text)
                            if stream_handler:
                                stream_handler("thinking", event_text)
                        else:
                            content_parts.append(event_text)
                            if stream_handler:
                                stream_handler("content", event_text)

                rc = getattr(delta, "reasoning_content", None)
                if rc:
                    reasoning_parts.append(rc)
                    if stream_handler:
                        stream_handler("thinking", rc)

                if delta.tool_calls:
                    for tc_delta in delta.tool_calls:
                        idx = tc_delta.index
                        if idx not in tool_calls_map:
                            tool_calls_map[idx] = {
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            }
                        entry = tool_calls_map[idx]
                        if tc_delta.id:
                            entry["id"] = tc_delta.id
                        if tc_delta.type:
                            entry["type"] = tc_delta.type
                        if tc_delta.function:
                            if tc_delta.function.name:
                                entry["function"]["name"] += tc_delta.function.name
                            if tc_delta.function.arguments:
                                entry["function"]["arguments"] += tc_delta.function.arguments
        except Exception as e:
            if not content_parts and not reasoning_parts and not tool_calls_map:
                raise RetryableLLMError(f"streaming failed before output: {e}") from e
            logger.warning(
                "Streaming interrupted (%s), returning partial content (%s chunks)",
                e,
                len(content_parts),
            )
            finish_reason = "error"

        for event_type, event_text in reasoning_tag_parser.flush():
            if event_type == "thinking":
                reasoning_parts.append(event_text)
                if stream_handler:
                    stream_handler("thinking", event_text)
            else:
                content_parts.append(event_text)
                if stream_handler:
                    stream_handler("content", event_text)

        latency = (time.time() - start_time) * 1000
        content = "".join(content_parts)
        tool_calls = None
        reasoning_content = None

        try:
            reasoning_content = "".join(reasoning_parts) if reasoning_parts else None

            if tool_calls_map:
                tool_calls = [
                    ToolCall.from_dict(tool_calls_map[idx])
                    for idx in sorted(tool_calls_map.keys())
                ]

            if not tool_calls and content:
                parsed = HermesToolCallParser.parse(content)
                if parsed:
                    tool_calls = parsed
                    content = ""
                else:
                    parsed = XMLToolCallParser.parse(content)
                    if parsed:
                        tool_calls = parsed
                        content = ""
                    else:
                        parsed = JsonCodeBlockParser.parse(content, available_tools)
                        if parsed:
                            logger.info(
                                "Parsed %s tool calls from JSON code block fallback (streaming)",
                                len(parsed),
                            )
                            tool_calls = parsed
                            content = ""
        except (ValueError, KeyError, TypeError) as e:
            logger.warning("Post-streaming tool parsing failed (non-fatal): %s", e)
            tool_calls = None

        content, reasoning_content = self._strip_embedded_reasoning_tags(content, reasoning_content)
        message = ChatMessage.assistant(
            content=content or None,
            tool_calls=tool_calls,
            reasoning_content=reasoning_content,
        )

        return CompletionResult(
            message=message,
            usage=CompletionUsage(),
            model=model_name,
            finish_reason=finish_reason,
            latency_ms=latency,
        )
