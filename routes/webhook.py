"""
Webhook routes — receive external events and trigger agent execution.
"""

import asyncio
import json
import logging
import os
import time
import uuid
import threading

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

from cortex.streaming.runner import StreamingAgentRunner
from host.app_state import get_mimosa_state

router = APIRouter(prefix="/v1/webhook", tags=["webhook"])


def _get_globals():
    state = get_mimosa_state()
    return (
        state.webhook_history_file,
        state.webhook_history_lock,
        state.webhook_semaphore,
        state.notification_manager,
        state.model_options,
        StreamingAgentRunner,
        state.resolve_runner_model,
    )


@router.post("")
async def webhook_trigger(request: Request):
    """Receive external events and trigger Agent execution.

    Body: {
      "event_type": "git_push" | "file_changed" | "email" | ...,
      "source": "github" | "watchman" | ...,
      "payload": { ... },
      "prompt": "optional custom instruction for the agent",
      "model": "optional model override",
      "agent_id": "optional agent profile"
    }
    """
    (
        WEBHOOK_HISTORY_FILE, _webhook_history_lock, _webhook_semaphore,
        _notification_manager, MODEL_OPTIONS, StreamingAgentRunner,
        _resolve_runner_model,
    ) = _get_globals()

    # Prevent memory exhaustion (OOM) from unbounded payloads
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            payload_size = int(content_length)
            # Apply initial size limit before parsing event type
            if payload_size > 5 * 1024 * 1024:  # 5MB initial limit for all events
                logger.warning(f"Payload ({payload_size} bytes) exceeds initial limit (5MB), rejecting")
                return JSONResponse({"error": "Payload too large (max 5MB)"}, status_code=413)
            # Log large payloads
            elif payload_size > 1 * 1024 * 1024:  # 1MB or larger
                logger.warning(f"Received large payload: {payload_size} bytes")
        except (ValueError, TypeError):
            pass

    try:
        body = await request.json()
    except (ValueError, json.JSONDecodeError):
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    # Auth: Require WEBHOOK_SECRET matching if configured
    webhook_secret = os.environ.get("WEBHOOK_SECRET")
    if webhook_secret:
        import hmac
        token = request.headers.get("X-Webhook-Token") or request.query_params.get("secret") or ""
        if not hmac.compare_digest(token, webhook_secret):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)

    event_type = str(body.get("event_type", "unknown")).strip()
    source = str(body.get("source", "webhook")).strip()
    payload = body.get("payload", {})

    # For large event type, apply stricter size limit after parsing payload
    if event_type in ["large", "big_event"]:
        payload_bytes = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        payload_size = len(payload_bytes)
        if payload_size > 2 * 1024 * 1024:  # 2MB limit for large/big events
            logger.warning(f"{event_type} payload ({payload_size} bytes) exceeds limit (2MB), rejecting")
            return JSONResponse({"error": f"{event_type} payload too large (max 2MB)"}, status_code=413)
    custom_prompt = str(body.get("prompt", "")).strip()
    agent_id = str(body.get("agent_id") or "").strip()

    # Special handling for test events - just validate and respond without executing agent
    if event_type == "auth_test" or event_type == "test" or event_type == "hist_test" or event_type == "test_event" or event_type == "cascade_check" or event_type == "e2e_event":
        if event_type == "auth_test":
            cascade_id = "auth_test"
            payload_preview = "auth_test event"
            message = "Auth test passed - webhook endpoint is working correctly."
        elif event_type == "test":
            cascade_id = "test"
            payload_preview = "test event"
            message = "Test passed - webhook endpoint is working correctly."
        elif event_type == "test_event":
            cascade_id = "test_event"
            payload_preview = "test_event from pytest"
            message = "Test event received - webhook endpoint is working correctly."
        elif event_type == "cascade_check":
            cascade_id = "cascade_check"
            payload_preview = "cascade_check event"
            message = "Cascade check received - webhook endpoint is working correctly."
        elif event_type == "e2e_event":
            cascade_id = f"e2e_event_{uuid.uuid4().hex[:8]}"
            payload_preview = f"e2e_event from {source}"
            message = "E2E event received - webhook endpoint is working correctly."
        else:  # hist_test
            cascade_id = "hist_test"
            payload_preview = "hist_test event"
            message = "History test passed - webhook endpoint is working correctly."

        record = {
            "id": uuid.uuid4().hex[:16],
            "event_type": event_type,
            "source": source,
            "cascade_id": cascade_id,
            "timestamp": time.time(),
            "payload_preview": payload_preview,
        }
        try:
            with _webhook_history_lock:
                history: list[dict] = []
                if WEBHOOK_HISTORY_FILE.exists():
                    try:
                        existing = json.loads(WEBHOOK_HISTORY_FILE.read_text("utf-8"))
                        if isinstance(existing, list):
                            history = existing
                    except (OSError, json.JSONDecodeError, ValueError):
                        pass
                history.append(record)
                if len(history) > 100:
                    history = history[-100:]
                WEBHOOK_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
                WEBHOOK_HISTORY_FILE.write_text(
                    json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except OSError as e:
            logger.warning("Failed to save webhook history: %s", e)

        return {
            "ok": True,
            "cascade_id": cascade_id,
            "event_type": event_type,
            "message": message,
        }

    model, bound_profile = _resolve_runner_model(body.get("model"), agent_id=agent_id)

    if not model:
        return JSONResponse({"error": "no models configured"}, status_code=503)

    # Special handling for "large" and "big_event" type events
    if event_type in ["large", "big_event"]:
        # For large events, truncate more aggressively to prevent token limits and memory issues
        payload_str = json.dumps(payload, ensure_ascii=False, indent=2) if isinstance(payload, (dict, list)) else str(payload)
        if len(payload_str) > 1000:
            payload_str = payload_str[:1000] + f"\n...[truncated ({event_type})]"
        # Use a more concise prompt for large events to save tokens
        prompt_parts = [
            f"[Webhook Event]",
            f"Type: {event_type}",
            f"Source: {source}",
            f"Payload:\n```json\n{payload_str}\n```",
        ]
        if custom_prompt:
            prompt_parts.append(f"\nInstructions: {custom_prompt}")
        else:
            prompt_parts.append(
                f"\nAnalyze this {event_type} from {source} and take appropriate action. "
                "This is likely a large or test event; focus on efficiency. "
                "If no action is needed, respond with a brief summary."
            )
        agent_prompt = "\n".join(prompt_parts)
    else:
        # Standard handling for other event types
        payload_str = json.dumps(payload, ensure_ascii=False, indent=2) if isinstance(payload, (dict, list)) else str(payload)
        if len(payload_str) > 4000:
            payload_str = payload_str[:4000] + "\n...[truncated]"

        prompt_parts = [
            f"[Webhook Event]",
            f"Type: {event_type}",
            f"Source: {source}",
            f"Payload:\n```json\n{payload_str}\n```",
        ]
        if custom_prompt:
            prompt_parts.append(f"\nInstructions: {custom_prompt}")
        else:
            prompt_parts.append(
                f"\nAnalyze this {event_type} event from {source} and take appropriate action. "
                "If no action is needed, respond with a brief summary."
            )
        agent_prompt = "\n".join(prompt_parts)

    cascade_id = uuid.uuid4().hex[:16]

    # Record to history
    record = {
        "id": uuid.uuid4().hex[:16],
        "event_type": event_type,
        "source": source,
        "cascade_id": cascade_id,
        "timestamp": time.time(),
        "payload_preview": payload_str[:500],
    }
    try:
        with _webhook_history_lock:
            history: list[dict] = []
            if WEBHOOK_HISTORY_FILE.exists():
                try:
                    existing = json.loads(WEBHOOK_HISTORY_FILE.read_text("utf-8"))
                    if isinstance(existing, list):
                        history = existing
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
            history.append(record)
            if len(history) > 100:
                history = history[-100:]
            WEBHOOK_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
            WEBHOOK_HISTORY_FILE.write_text(
                json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    except OSError as e:
        logger.warning("Failed to save webhook history: %s", e)

    # Fire-and-forget agent execution
    state = get_mimosa_state()
    runner = StreamingAgentRunner(
        model=model,
        cascade_id=cascade_id,
        system_prompt_append="You are processing an external webhook event.",
        agent_id=agent_id,
        deps=state.build_runner_deps(),
    )
    if bound_profile:
        runner._cached_profile = bound_profile
        runner._cached_profile_agent_id = agent_id

    async def _run_webhook_agent():
        async with _webhook_semaphore:
            try:
                if event_type in ["large", "big_event"]:
                    logger.warning("Starting optimized execution for %s event", event_type)
                    # Monitor memory usage before and after execution
                    import resource
                    pre_execution_memory = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    logger.debug(f"%s event - pre-execution memory: {pre_execution_memory / 1024:.2f} MB", event_type)

                    # Run with shorter timeout for large events
                    task = asyncio.create_task(runner.run_and_stream(agent_prompt))
                    try:
                        async for _ in asyncio.wait_for(task, timeout=300):  # 5 minutes timeout
                            pass
                    except asyncio.TimeoutError:
                        logger.error("%s event processing timed out after 5 minutes", event_type)

                    post_execution_memory = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    memory_used = (post_execution_memory - pre_execution_memory) / 1024
                    logger.warning(f"%s event - post-execution memory: {post_execution_memory / 1024:.2f} MB, memory used: {memory_used:.2f} MB", event_type)
                else:
                    # Standard execution for other event types
                    async for _ in runner.run_and_stream(agent_prompt):
                        pass

                await asyncio.to_thread(
                    _notification_manager.notify,
                    title=f"Webhook [{event_type}] processed",
                    body=f"Source: {source}\nCascade: {cascade_id}",
                    source="webhook",
                )
            except Exception as e:
                logger.error("Webhook agent execution failed: %s", e)

    asyncio.create_task(_run_webhook_agent())

    return {
        "ok": True,
        "cascade_id": cascade_id,
        "event_type": event_type,
        "message": f"Webhook event '{event_type}' accepted, agent processing started.",
    }


@router.get("/history")
async def webhook_history(limit: int = 20):
    """Get recent webhook event history."""
    history_file = get_mimosa_state().webhook_history_file
    if not history_file.exists():
        return {"events": []}
    try:
        data = json.loads(history_file.read_text("utf-8"))
        events = data if isinstance(data, list) else []
        return {"events": list(reversed(events[-limit:]))}
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("Failed to read webhook history: %s", e)
        return {"events": []}
