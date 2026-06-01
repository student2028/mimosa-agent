"""Retry helpers for LLM API calls."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any, Callable

from cortex.llm.parsers import CompletionResult, RetryableLLMError

logger = logging.getLogger(__name__)


def format_error(error: Exception) -> str:
    name = type(error).__name__
    return f"{name}: {error}"


def should_retry_error(error: Exception) -> bool:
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


class RetryHelper:
    """Encapsulates retry policy and backoff for LLM calls."""

    def __init__(
        self,
        *,
        max_retries: int,
        retry_base_delay: float,
        retry_max_delay: float,
    ) -> None:
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self.retry_max_delay = retry_max_delay

    def retry_delay(self, attempt: int) -> float:
        base = self.retry_base_delay * (2 ** max(0, attempt - 1))
        capped = min(base, self.retry_max_delay)
        jitter = capped * random.uniform(0.1, 0.3)
        return capped + jitter

    def with_retry_sync(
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
                if attempt >= max_attempts or not should_retry_error(e):
                    raise

                delay = self.retry_delay(attempt)
                logger.warning(
                    "Retrying LLM call for model '%s' after error (%s/%s, stream=%s, delay=%.2fs): %s",
                    model_name,
                    attempt,
                    max_attempts,
                    stream,
                    delay,
                    format_error(e),
                )
                time.sleep(delay)

        assert last_error is not None
        raise last_error

    async def with_retry_async(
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
                if attempt >= max_attempts or not should_retry_error(e):
                    raise

                delay = self.retry_delay(attempt)
                logger.warning(
                    "Retrying async LLM call for model '%s' after error (%s/%s, stream=%s, delay=%.2fs): %s",
                    model_name,
                    attempt,
                    max_attempts,
                    stream,
                    delay,
                    format_error(e),
                )
                await asyncio.sleep(delay)

        assert last_error is not None
        raise last_error
