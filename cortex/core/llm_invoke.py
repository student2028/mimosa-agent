"""LLM invocation with rate-limit retry for CascadeExecutor."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from cortex.llm.client import CompletionResult
from cortex.llm.message import ChatMessage

if TYPE_CHECKING:
    from cortex.core.engine import CascadeExecutor

logger = logging.getLogger(__name__)

_BACKOFF_SECS = [15, 30, 60]
_MAX_RETRIES = 3


def _rate_limit_wait(executor: CascadeExecutor, wait: float, *, async_path: bool) -> None:
    elapsed = 0.0
    while elapsed < wait:
        if executor._canceled:
            raise asyncio.CancelledError("Canceled during rate-limit backoff")
        step = min(0.5, wait - elapsed)
        if async_path:
            raise RuntimeError("use _rate_limit_wait_async")
        time.sleep(step)
        elapsed += step


async def _rate_limit_wait_async(executor: CascadeExecutor, wait: float) -> None:
    elapsed = 0.0
    while elapsed < wait:
        if executor._canceled:
            raise asyncio.CancelledError("Canceled during rate-limit backoff")
        step = min(0.5, wait - elapsed)
        await asyncio.sleep(step)
        elapsed += step


def _is_rate_limit(exc: Exception) -> bool:
    err_msg = str(exc).lower()
    return "429" in str(exc) or "rate limit" in err_msg or "too many" in err_msg


def _stream_handler(executor: CascadeExecutor):
    def _intercept(chunk_type: str, chunk_data: Any) -> None:
        if executor._canceled:
            raise asyncio.CancelledError("Canceled by user")
        if executor._on_llm_chunk:
            executor._on_llm_chunk(chunk_type, chunk_data)

    return _intercept


def call_llm(executor: CascadeExecutor, messages: list[ChatMessage], tools: list[dict]) -> CompletionResult:
    """Call the LLM with retry support for 429 rate limits (sync)."""
    max_out = executor.config.prompt.max_output_tokens or None
    handler = _stream_handler(executor)

    for attempt in range(_MAX_RETRIES + 1):
        if attempt == 0:
            executor._maybe_write_prompt_snapshot(messages, tools)
        try:
            return executor.llm_client.request_chat_completion(
                messages=messages,
                tools=tools if tools else None,
                model=executor.config.model,
                temperature=executor.config.temperature,
                max_tokens=max_out,
                stream=True,
                stream_handler=handler,
            )
        except Exception as e:
            if _is_rate_limit(e) and attempt < _MAX_RETRIES:
                wait = _BACKOFF_SECS[attempt]
                logger.warning(
                    "Rate limited (429), retry %s/%s in %ss...",
                    attempt + 1,
                    _MAX_RETRIES,
                    wait,
                )
                if executor._on_llm_chunk:
                    executor._on_llm_chunk(
                        f"\n⏳ 请求频率受限，{wait}秒后自动重试 ({attempt + 1}/{_MAX_RETRIES})...\n",
                        "thought",
                    )
                elapsed = 0.0
                while elapsed < wait:
                    if executor._canceled:
                        raise asyncio.CancelledError("Canceled during rate-limit backoff") from e
                    time.sleep(min(0.5, wait - elapsed))
                    elapsed += 0.5
                continue
            raise


async def call_llm_async(
    executor: CascadeExecutor,
    messages: list[ChatMessage],
    tools: list[dict],
) -> CompletionResult:
    """Call the LLM with retry support for 429 rate limits (async)."""
    max_out = executor.config.prompt.max_output_tokens or None
    handler = _stream_handler(executor)

    for attempt in range(_MAX_RETRIES + 1):
        if attempt == 0:
            executor._maybe_write_prompt_snapshot(messages, tools)
        try:
            return await executor.llm_client.request_chat_completion_async(
                messages=messages,
                tools=tools if tools else None,
                model=executor.config.model,
                temperature=executor.config.temperature,
                max_tokens=max_out,
                stream=True,
                stream_handler=handler,
            )
        except Exception as e:
            if _is_rate_limit(e) and attempt < _MAX_RETRIES:
                wait = _BACKOFF_SECS[attempt]
                logger.warning(
                    "Rate limited (429), retry %s/%s in %ss...",
                    attempt + 1,
                    _MAX_RETRIES,
                    wait,
                )
                if executor._on_llm_chunk:
                    executor._on_llm_chunk(
                        f"\n⏳ 请求频率受限，{wait}秒后自动重试 ({attempt + 1}/{_MAX_RETRIES})...\n",
                        "thought",
                    )
                await _rate_limit_wait_async(executor, wait)
                continue
            raise
