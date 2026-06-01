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
import logging
import time
from typing import Any, Callable

from cortex.llm.message import ChatMessage, FunctionCall, ToolCall
from cortex.llm.models import ModelInfo, ModelProvider, get_model_registry
from cortex.llm.parsers import (
    CompletionResult,
    CompletionUsage,
    EmbeddedReasoningTagParser,
    HermesToolCallParser,
    JsonCodeBlockParser,
    RetryableLLMError,
    XMLToolCallParser,
)
from cortex.llm.request_build import build_request_kwargs
from cortex.llm.retry import RetryHelper, format_error, should_retry_error

logger = logging.getLogger(__name__)

__all__ = [
    "CompletionResult",
    "CompletionUsage",
    "EmbeddedReasoningTagParser",
    "HermesToolCallParser",
    "JsonCodeBlockParser",
    "LLMClient",
    "RetryableLLMError",
    "XMLToolCallParser",
]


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
        self._retry_helper = RetryHelper(
            max_retries=self.max_retries,
            retry_base_delay=self.retry_base_delay,
            retry_max_delay=self.retry_max_delay,
        )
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
        available_tools, request_kwargs = build_request_kwargs(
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

        return self._retry_helper.with_retry_sync(
            _attempt, model_name=model_name, stream=stream
        )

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

        return self._retry_helper.with_retry_sync(
            _attempt, model_name=model_name, stream=stream
        )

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
        available_tools, request_kwargs = build_request_kwargs(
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

        return await self._retry_helper.with_retry_async(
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

    def _retry_delay(self, attempt: int) -> float:
        return self._retry_helper.retry_delay(attempt)

    def _should_retry_error(self, error: Exception) -> bool:
        return should_retry_error(error)

    @staticmethod
    def _format_error(error: Exception) -> str:
        return format_error(error)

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
        return build_request_kwargs(
            messages=messages,
            tools=tools,
            model_name=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            extra_kwargs=extra_kwargs,
        )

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
