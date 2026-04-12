"""
HTTP/SSE client for Cortex FastAPI backend.
Uses persistent httpx.AsyncClient with connection pooling.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncGenerator, Dict, Any, Optional, List

import httpx

logger = logging.getLogger("cortex.acp.client")

# Defense-in-depth: max prompt size (2 MB), matching moltbot's MAX_PROMPT_BYTES
MAX_PROMPT_BYTES = 2 * 1024 * 1024


class CortexClient:
    """
    Production HTTP/SSE client for the Cortex Agent Server.
    
    Endpoints used:
      POST /v1/chat/completions  — stream agent response as SSE
      POST /v1/cascade/{id}/cancel — abort active run
      GET  /v1/cascade/list       — list sessions
      GET  /v1/cascade/{id}/status — session status
      GET  /v1/health              — health check
    """

    def __init__(self, api_base: str = "http://127.0.0.1:8000"):
        self.api_base = api_base.rstrip("/")
        # Persistent client for connection pooling
        self._client = httpx.AsyncClient(
            base_url=self.api_base,
            timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0),
        )

    async def close(self):
        await self._client.aclose()

    async def health_check(self) -> bool:
        try:
            resp = await self._client.get("/health")
            return resp.status_code == 200
        except (OSError, ConnectionError):
            return False

    async def list_sessions(self, limit: int = 100) -> List[Dict[str, Any]]:
        try:
            resp = await self._client.get("/v1/cascade/list", params={"limit": limit})
            if resp.status_code == 200:
                data = resp.json()
                return data.get("sessions", []) if isinstance(data, dict) else data
        except (OSError, ConnectionError) as e:
            logger.warning(f"Failed to list sessions: {e}")
        return []

    async def get_session_status(self, cascade_id: str) -> Optional[Dict[str, Any]]:
        try:
            resp = await self._client.get(f"/v1/cascade/{cascade_id}/status")
            if resp.status_code == 200:
                return resp.json()
        except (OSError, ConnectionError) as e:
            logger.warning(f"Failed to get session status: {e}")
        return None

    async def chat_stream(
        self,
        cascade_id: str,
        prompt_text: str,
        model: Optional[str] = None,
        system_prompt_append: str = "",
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        POST to /v1/chat/completions and yield parsed SSE event dicts.
        Each yielded dict: {"event": "stream"|"done"|"error", "data": ...}
        """
        if len(prompt_text.encode("utf-8")) > MAX_PROMPT_BYTES:
            yield {"event": "error", "data": f"Prompt exceeds max size ({MAX_PROMPT_BYTES} bytes)"}
            return

        payload: Dict[str, Any] = {
            "cascade_id": cascade_id,
            "messages": [{"role": "user", "content": prompt_text}],
        }
        if model:
            payload["model"] = model
        if system_prompt_append:
            payload["system_prompt_append"] = system_prompt_append

        try:
            async with self._client.stream("POST", "/v1/chat/completions", json=payload) as response:
                if response.status_code != 200:
                    body = await response.aread()
                    error_msg = body.decode("utf-8", errors="replace")[:500]
                    logger.error(f"Cortex returned {response.status_code}: {error_msg}")
                    yield {"event": "error", "data": f"Server error {response.status_code}: {error_msg}"}
                    return

                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line or line.startswith(":"):
                        continue

                    if not line.startswith("data:"):
                        continue

                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        yield {"event": "done", "data": None}
                        return

                    try:
                        data = json.loads(data_str)
                        yield {"event": "stream", "data": data}
                    except json.JSONDecodeError as e:
                        logger.error(f"JSON decode error: {e}")

                # If we exhausted lines without [DONE], still signal completion
                yield {"event": "done", "data": None}

        except asyncio.CancelledError:
            logger.info(f"Stream cancelled for cascade {cascade_id}")
            raise
        except httpx.ConnectError as e:
            logger.error(f"Cannot connect to Cortex server at {self.api_base}: {e}")
            yield {"event": "error", "data": f"Cannot connect to Cortex server: {e}"}
        except Exception as e:
            logger.error(f"Stream request failed: {e}", exc_info=True)
            yield {"event": "error", "data": str(e)}

    async def abort(self, cascade_id: str) -> bool:
        try:
            resp = await self._client.post(f"/v1/cascade/{cascade_id}/cancel")
            if resp.status_code == 200:
                logger.info(f"Aborted cascade {cascade_id}")
                return True
            logger.warning(f"Abort returned {resp.status_code} for {cascade_id}")
            return False
        except (OSError, ConnectionError) as e:
            logger.error(f"Failed to abort {cascade_id}: {e}")
            return False
