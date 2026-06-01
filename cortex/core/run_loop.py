"""Core agent invocation loop (sync and async)."""

from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import TYPE_CHECKING

from cortex.config.settings import HookAction
from cortex.tools.base import StepResult, StepSource, StepType
from cortex.state.trajectory import TerminationReason, CortexTrajectoryStep
from cortex.llm.message import ChatMessage

if TYPE_CHECKING:
    from cortex.core.engine import CascadeExecutor

logger = logging.getLogger(__name__)


def run_loop(executor: "CascadeExecutor", user_input: str, active_files: list[str] | None) -> str:
    """Sync core Agent loop."""

    invocation_count = 0
    last_text_response = ""
    _consecutive_error_sig: str | None = None
    _consecutive_error_count: int = 0
    _CIRCUIT_BREAKER_THRESHOLD = 3
    _consecutive_length_truncations = 0
    _consecutive_finish_nudges = 0

    while invocation_count < executor.config.max_invocations:
        # Check cancellation
        if executor._canceled:
            if executor._cancel_superseded:
                executor._trajectory.termination_reason = TerminationReason.SUPERSEDED
                return last_text_response or "Interrupted by a new message."
            executor._trajectory.termination_reason = TerminationReason.USER_CANCELED
            return last_text_response or "Canceled by user."

        invocation_count += 1
        logger.debug(f"Invocation {invocation_count}/{executor.config.max_invocations}")

        # ── Step 1: Build prompt messages ──
        messages = executor._build_prompt(user_input, active_files)

        # ── Step 2: Get tool schemas ──
        tools = executor.tool_registry.get_openai_tools(
            exclude=executor.config.disabled_tools,
            include=executor.config.allowed_tools,
        )

        # ── Step 3: Call LLM ──
        try:
            completion = executor._call_llm(messages, tools)
        except asyncio.CancelledError:
            if executor._canceled:
                if executor._cancel_superseded:
                    executor._trajectory.termination_reason = TerminationReason.SUPERSEDED
                    return last_text_response or "Interrupted by a new message."
                executor._trajectory.termination_reason = TerminationReason.USER_CANCELED
                return last_text_response or "Canceled by user."
            raise

        # Track token usage (BEFORE callback so total_* is up-to-date)
        executor._total_prompt_tokens += completion.usage.prompt_tokens
        executor._total_completion_tokens += completion.usage.completion_tokens

        if executor._on_llm_response:
            executor._on_llm_response(completion)
        executor._last_prompt_tokens = completion.usage.prompt_tokens
        executor._last_completion_tokens = completion.usage.completion_tokens

        assistant_msg = completion.message

        # ── Step 4: Check for tool calls ──
        if not assistant_msg.has_tool_calls():
            last_text_response = assistant_msg.content or ""

            # Handle output truncation (finish_reason='length'):
            # If the LLM was cut off mid-generation, record the partial
            # text and CONTINUE the loop so it can resume.
            if completion.finish_reason == "length":
                _consecutive_length_truncations += 1
                if _consecutive_length_truncations >= 15:
                    logger.error("Maximum consecutive length truncations reached (15). Aborting loop.")
                    last_text_response = "[Error] Maximum consecutive length truncations reached. Aborting to prevent infinite loop."
                    executor._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
                    break

                logger.warning(
                    "LLM output truncated (finish_reason=length) at invocation %d, "
                    "continuing loop to let the model resume.",
                    invocation_count,
                )
                text_step = executor._trajectory.create_step(
                    step_type=StepType.INFORM,
                    source=StepSource.MODEL,
                )
                text_step.assistant_message = assistant_msg
                text_step.mark_done(last_text_response)
                continue  # ← continue, NOT break
            else:
                _consecutive_length_truncations = 0

            # If the response is empty, retry a few times before giving up
            # (small models sometimes produce empty responses spuriously)
            if not last_text_response:
                empty_retries = getattr(executor, '_empty_retries', 0)
                if empty_retries < 2:
                    executor._empty_retries = empty_retries + 1
                    logger.warning(
                        "Empty response from model (retry %d/2), retrying...",
                        empty_retries + 1,
                    )
                    continue
                executor._empty_retries = 0
            else:
                executor._empty_retries = 0

            todo_list = executor._execution_context.metadata.get("todo_list")
            if isinstance(todo_list, list):
                has_pending = any(t.get("status") in ("pending", "in_progress") for t in todo_list)
                if has_pending:
                    _todo_nudge_retries = getattr(executor, '_todo_nudge_retries', 0)
                    if _todo_nudge_retries < 3:
                        executor._todo_nudge_retries = _todo_nudge_retries + 1
                        logger.warning("Agent returned NO_TOOL_CALL but has pending todos. Nudging (retry %d/3).", executor._todo_nudge_retries)
                        nudge_msg = "NUDGE: There are still pending or in_progress tasks in your todo list. Please invoke the appropriate tool to execute the next task. Do not stop."
                        text_step = executor._trajectory.create_step(
                            step_type=StepType.USER_INPUT,
                            source=StepSource.SYSTEM,
                        )
                        text_step.output = nudge_msg
                        text_step.mark_done(nudge_msg)
                        continue
                    else:
                        logger.warning("Agent returned NO_TOOL_CALL with pending todos, but max nudge retries reached.")

            executor._trajectory.termination_reason = TerminationReason.NO_TOOL_CALL

            # Record the assistant message as a step
            text_step = executor._trajectory.create_step(
                step_type=StepType.INFORM,
                source=StepSource.MODEL,
            )
            text_step.assistant_message = assistant_msg
            text_step.mark_done(last_text_response)
            break

        # ── Step 5: Execute tool calls (PARALLEL) ──
        # Implements core engine's goroutine + sync.WaitGroup pattern.
        # All independent tool calls from the same LLM response run concurrently.
        _consecutive_length_truncations = 0
        tool_calls = assistant_msg.tool_calls
        steps: list[CortexTrajectoryStep] = []
        finish_result: str | None = None
        finish_nudge: str | None = None

        # Pre-create all steps (ordering matters for trajectory)
        for tool_call in tool_calls:
            tool_name = tool_call.function.name
            arguments = tool_call.function.parsed_arguments()
            step = executor._trajectory.create_step(
                step_type=executor._resolve_step_type(tool_name),
                source=StepSource.MODEL,
                tool_call=tool_call,
                arguments=arguments,
            )
            step.assistant_message = assistant_msg
            steps.append(step)

        def _exec_one(idx: int) -> tuple[int, StepResult, str | None]:
            """Execute a single tool call (runs in thread pool)."""
            tc = tool_calls[idx]
            step = steps[idx]
            t_name = tc.function.name
            t_args = tc.function.parsed_arguments()

            # Built-in danger detection (Claude Code stopHooks-inspired)
            from cortex.extensions.hooks import detect_danger
            danger = detect_danger(t_name, t_args)
            if danger:
                logger.warning("DANGER DETECTED: %s — %s", t_name, danger)
                return idx, StepResult.error_result(
                    f"⛔ BLOCKED: {danger}. This command is too dangerous to auto-execute. "
                    f"If the user explicitly requested this, use ask_user_question to confirm first."
                ), None

            if not executor.config.fire_hook(HookAction.PRE_RUN_COMMAND, {
                "tool_name": t_name, "arguments": t_args,
            }):
                return idx, StepResult.error_result("Blocked by hook"), None

            allowed, hook_err = executor._run_stop_hook_block(t_name, t_args)
            if not allowed:
                return idx, StepResult(
                    output=hook_err,
                    success=False,
                    error=hook_err,
                ), None

            step.mark_running()
            if executor._on_step_start:
                executor._on_step_start(step)

            logger.info(
                "Executing tool (%s): %s args=%s",
                "sync", # roughly
                t_name,
                json.dumps(t_args, ensure_ascii=False)[:200],
            )
            result = executor._execute_tool(t_name, t_args)
            nudge = None
            result, nudge = executor._apply_token_budget_to_finish_result(t_name, result)
            return idx, result, nudge

        # --- Intelligent Concurrency ---
        # Pure info-gathering tools are safe to execute concurrently to save time.
        # Any tool interacting with GUI or filesystem is executed sequentially to preserve causality.
        _CONCURRENT_SAFE = {"search_web", "read_url_content", "view_file", "list_dir", "grep_search", "run_command"}
        use_concurrent = len(tool_calls) > 1 and all(tc.function.name in _CONCURRENT_SAFE for tc in tool_calls)

        raw_results: list[tuple[int, StepResult, str | None]] = []

        if use_concurrent:
            logger.info("Executing %d read-only tools concurrently", len(tool_calls))
            max_workers = min(len(tool_calls), 8)
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {pool.submit(_exec_one, i): i for i in range(len(tool_calls))}
                for future in as_completed(futures):
                    if executor._canceled:
                        for f in futures: f.cancel()
                        break
                    raw_results.append(future.result())
        else:
            logger.info("Executing %d tools sequentially to preserve causality", len(tool_calls))
            for i in range(len(tool_calls)):
                if executor._canceled:
                    break
                raw_results.append(_exec_one(i))

        # Process results (ensuring final logs and arrays are appended exactly in original order)
        for item in sorted(raw_results, key=lambda x: x[0]):
            idx, result, nudge = item

            if nudge:
                finish_nudge = nudge
            step = steps[idx]
            tc = tool_calls[idx]
            t_name = tc.function.name

            # Record result
            if result.success:
                step.mark_done(result.output)
                _consecutive_error_sig = None
                _consecutive_error_count = 0
                logger.info(
                    "Tool %s succeeded: %s",
                    t_name, (result.output or "")[:150],
                )
            else:
                step.mark_error(result.error or result.output)
                # Circuit breaker: detect consecutive identical errors
                err_sig = f"{t_name}::{(result.error or result.output)[:120]}"
                if err_sig == _consecutive_error_sig:
                    _consecutive_error_count += 1
                else:
                    _consecutive_error_sig = err_sig
                    _consecutive_error_count = 1
            if result.metadata:
                step.metadata.update(result.metadata)

            # If same error repeated N times, override tool message
            # with a hint so the LLM tries a different approach
            if _consecutive_error_count >= _CIRCUIT_BREAKER_THRESHOLD:
                hint = (
                    f"⚠️ CIRCUIT BREAKER: Tool '{t_name}' has failed "
                    f"{_consecutive_error_count} times in a row with the "
                    f"same error. DO NOT retry the same command. Either "
                    f"fix the root cause, try a completely different "
                    f"approach, or report the error to the user."
                )
                step.tool_message = ChatMessage.tool_result(
                    tc.id, f"{result.output}\n\n{hint}", name=t_name
                )
                logger.warning(
                    "Circuit breaker triggered: %s failed %d times",
                    t_name, _consecutive_error_count,
                )
            else:
                # Build tool result — include screenshot image if present
                tool_content: str | list = result.output
                if result.metadata.get("screenshot_base64"):
                    b64 = result.metadata["screenshot_base64"]
                    fmt = result.metadata.get("format", "png")
                    tool_content = [
                        {"type": "text", "text": result.output or "Screenshot attached."},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/{fmt};base64,{b64}",
                            },
                        },
                    ]
                step.tool_message = ChatMessage.tool_result(
                    tc.id, tool_content, name=t_name
                )

            if executor._on_step_complete:
                executor._on_step_complete(step)

            executor.config.fire_hook(HookAction.POST_RUN_COMMAND, {
                "tool_name": t_name,
                "result": result.output,
                "success": result.success,
            })

            if result.metadata.get("is_finish"):
                finish_result = result.output
            elif result.metadata.get("awaiting_answer"):
                finish_result = result.output

        if finish_nudge:
            _consecutive_finish_nudges += 1
            if _consecutive_finish_nudges >= 15:
                logger.error("Too many finish blocked users nudges (15). Allowing finish to pass.")
                executor._trajectory.termination_reason = TerminationReason.FINISH_TOOL
                return finish_result or finish_nudge

            nu = executor._trajectory.create_step(
                step_type=StepType.USER_INPUT,
                source=StepSource.SYSTEM,
            )
            nu.output = finish_nudge
            nu.mark_done(finish_nudge)
        else:
            _consecutive_finish_nudges = 0

        if finish_result is not None:
            executor._trajectory.termination_reason = TerminationReason.FINISH_TOOL
            return finish_result

        # ── Step 6: Checkpoint ──
        if executor.config.checkpoint_enabled and executor.config.checkpoint_dir:
            executor._save_checkpoint()

    else:
        # Max invocations reached
        executor._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
        logger.warning(f"Max invocations ({executor.config.max_invocations}) reached")

    if not last_text_response:
        if executor._trajectory.termination_reason == TerminationReason.NO_TOOL_CALL:
            return "[Error] Model stopped generating and returned an empty response without tool calls."
        return executor._max_invocations_message("Max invocations reached.")
    if executor._trajectory.termination_reason == TerminationReason.MAX_INVOCATIONS:
        return executor._max_invocations_message(last_text_response)
    return last_text_response


async def run_loop_async(
    executor: "CascadeExecutor", user_input: str, active_files: list[str] | None
) -> str:
    """Async variant of the core Agent loop."""

    invocation_count = 0
    last_text_response = ""
    _consecutive_error_sig: str | None = None
    _consecutive_error_count: int = 0
    _CIRCUIT_BREAKER_THRESHOLD = 3
    _consecutive_length_truncations = 0
    _consecutive_finish_nudges = 0

    while invocation_count < executor.config.max_invocations:
        # Check cancellation
        if executor._canceled:
            if executor._cancel_superseded:
                executor._trajectory.termination_reason = TerminationReason.SUPERSEDED
                return last_text_response or "Interrupted by a new message."
            executor._trajectory.termination_reason = TerminationReason.USER_CANCELED
            return last_text_response or "Canceled by user."

        invocation_count += 1
        logger.debug(f"Invocation {invocation_count}/{executor.config.max_invocations}")

        # ── Step 1: Build prompt messages ──
        messages = await executor._build_prompt_async(user_input, active_files)

        # ── Step 2: Get tool schemas ──
        tools = executor.tool_registry.get_openai_tools(
            exclude=executor.config.disabled_tools,
            include=executor.config.allowed_tools,
        )

        # ── Step 3: Call LLM ──
        try:
            completion = await executor._call_llm_async(messages, tools)
        except asyncio.CancelledError:
            if executor._canceled:
                if executor._cancel_superseded:
                    executor._trajectory.termination_reason = TerminationReason.SUPERSEDED
                    return last_text_response or "Interrupted by a new message."
                executor._trajectory.termination_reason = TerminationReason.USER_CANCELED
                return last_text_response or "Canceled by user."
            raise

        # Track token usage (BEFORE callback so total_* is up-to-date)
        executor._total_prompt_tokens += completion.usage.prompt_tokens
        executor._total_completion_tokens += completion.usage.completion_tokens

        if executor._on_llm_response:
            executor._on_llm_response(completion)
        executor._last_prompt_tokens = completion.usage.prompt_tokens
        executor._last_completion_tokens = completion.usage.completion_tokens

        assistant_msg = completion.message

        # ── Step 4: Check for tool calls ──
        if not assistant_msg.has_tool_calls():
            last_text_response = assistant_msg.content or ""

            # Handle output truncation (finish_reason='length'):
            # If the LLM was cut off mid-generation, record the partial
            # text and CONTINUE the loop so it can resume.
            if completion.finish_reason == "length":
                _consecutive_length_truncations += 1
                if _consecutive_length_truncations >= 15:
                    logger.error("Maximum consecutive length truncations reached (15). Aborting loop.")
                    last_text_response = "[Error] Maximum consecutive length truncations reached. Aborting to prevent infinite loop."
                    executor._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
                    break

                logger.warning(
                    "LLM output truncated (finish_reason=length) at invocation %d, "
                    "continuing loop to let the model resume.",
                    invocation_count,
                )
                text_step = executor._trajectory.create_step(
                    step_type=StepType.INFORM,
                    source=StepSource.MODEL,
                )
                text_step.assistant_message = assistant_msg
                text_step.mark_done(last_text_response)
                continue  # ← continue, NOT break
            else:
                _consecutive_length_truncations = 0

            # If the response is empty, retry a few times before giving up
            # (small models sometimes produce empty responses spuriously)
            if not last_text_response:
                empty_retries = getattr(executor, '_empty_retries', 0)
                if empty_retries < 2:
                    executor._empty_retries = empty_retries + 1
                    logger.warning(
                        "Empty response from model (retry %d/2), retrying...",
                        empty_retries + 1,
                    )
                    continue
                executor._empty_retries = 0
            else:
                executor._empty_retries = 0

            todo_list = executor._execution_context.metadata.get("todo_list")
            if isinstance(todo_list, list):
                has_pending = any(t.get("status") in ("pending", "in_progress") for t in todo_list)
                if has_pending:
                    _todo_nudge_retries = getattr(executor, '_todo_nudge_retries', 0)
                    if _todo_nudge_retries < 3:
                        executor._todo_nudge_retries = _todo_nudge_retries + 1
                        logger.warning("Agent returned NO_TOOL_CALL but has pending todos. Nudging (retry %d/3).", executor._todo_nudge_retries)
                        nudge_msg = "NUDGE: There are still pending or in_progress tasks in your todo list. Please invoke the appropriate tool to execute the next task. Do not stop."
                        text_step = executor._trajectory.create_step(
                            step_type=StepType.USER_INPUT,
                            source=StepSource.SYSTEM,
                        )
                        text_step.output = nudge_msg
                        text_step.mark_done(nudge_msg)
                        continue
                    else:
                        logger.warning("Agent returned NO_TOOL_CALL with pending todos, but max nudge retries reached.")

            executor._trajectory.termination_reason = TerminationReason.NO_TOOL_CALL

            # Record the assistant message as a step
            text_step = executor._trajectory.create_step(
                step_type=StepType.INFORM,
                source=StepSource.MODEL,
            )
            text_step.assistant_message = assistant_msg
            text_step.mark_done(last_text_response)
            break

        # ── Step 5: Execute tool calls (PARALLEL) ──
        # Implements core engine's goroutine + sync.WaitGroup pattern.
        # All independent tool calls from the same LLM response run concurrently.
        _consecutive_length_truncations = 0
        tool_calls = assistant_msg.tool_calls
        steps: list[CortexTrajectoryStep] = []
        finish_result: str | None = None
        finish_nudge: str | None = None

        # Pre-create all steps (ordering matters for trajectory)
        for tool_call in tool_calls:
            tool_name = tool_call.function.name
            arguments = tool_call.function.parsed_arguments()
            step = executor._trajectory.create_step(
                step_type=executor._resolve_step_type(tool_name),
                source=StepSource.MODEL,
                tool_call=tool_call,
                arguments=arguments,
            )
            step.assistant_message = assistant_msg
            steps.append(step)

        async def _exec_one(idx: int) -> tuple[int, StepResult, str | None]:
            tc = tool_calls[idx]
            step = steps[idx]
            t_name = tc.function.name
            t_args = tc.function.parsed_arguments()

            from cortex.extensions.hooks import detect_danger
            danger = detect_danger(t_name, t_args)
            if danger:
                logger.warning("DANGER DETECTED: %s — %s", t_name, danger)
                return idx, StepResult.error_result(
                    f"⛔ BLOCKED: {danger}. This command is too dangerous to auto-execute. "
                    f"If the user explicitly requested this, use ask_user_question to confirm first."
                ), None

            if not executor.config.fire_hook(
                HookAction.PRE_RUN_COMMAND,
                {"tool_name": t_name, "arguments": t_args},
            ):
                return idx, StepResult.error_result("Blocked by hook"), None

            allowed, hook_err = await asyncio.to_thread(
                executor._run_stop_hook_block, t_name, t_args
            )
            if not allowed:
                return idx, StepResult(
                    output=hook_err,
                    success=False,
                    error=hook_err,
                ), None

            step.mark_running()
            if executor._on_step_start:
                executor._on_step_start(step)

            logger.info(
                "Executing tool (async): %s args=%s",
                t_name,
                json.dumps(t_args, ensure_ascii=False)[:200],
            )
            result = await executor._execute_tool_async(t_name, t_args)
            nudge = None
            result, nudge = executor._apply_token_budget_to_finish_result(t_name, result)
            return idx, result, nudge

        _CONCURRENT_SAFE = {"search_web", "read_url_content", "view_file", "list_dir", "grep_search", "run_command"}
        use_concurrent = len(tool_calls) > 1 and all(tc.function.name in _CONCURRENT_SAFE for tc in tool_calls)

        raw_results: list = []

        if use_concurrent:
            logger.info("Executing %d read-only tools concurrently (async)", len(tool_calls))
            tasks = [asyncio.create_task(_exec_one(i)) for i in range(len(tool_calls))]
            for t in tasks:
                executor._current_tasks.add(t)
            try:
                gathered = await asyncio.gather(*tasks, return_exceptions=True)
                for item in gathered:
                    if isinstance(item, BaseException):
                        if isinstance(item, (asyncio.CancelledError, KeyboardInterrupt)) and executor._canceled:
                            break
                        raise item
                    raw_results.append(item)
            finally:
                for t in tasks:
                    executor._current_tasks.discard(t)
        else:
            logger.info("Executing %d tools sequentially to preserve causality (async)", len(tool_calls))
            for i in range(len(tool_calls)):
                if executor._canceled:
                    break
                try:
                    raw_results.append(await _exec_one(i))
                except (asyncio.CancelledError, KeyboardInterrupt):
                    if executor._canceled:
                        break
                    raise

        # Process results (ensuring final logs and arrays are appended exactly in original order)
        for item in sorted(raw_results, key=lambda x: x[0]):
            idx, result, nudge = item

            if nudge:
                finish_nudge = nudge
            step = steps[idx]
            tc = tool_calls[idx]
            t_name = tc.function.name

            # Record result
            if result.success:
                step.mark_done(result.output)
                _consecutive_error_sig = None
                _consecutive_error_count = 0
                logger.info(
                    "Tool %s succeeded: %s",
                    t_name, (result.output or "")[:150],
                )
            else:
                step.mark_error(result.error or result.output)
                # Circuit breaker: detect consecutive identical errors
                err_sig = f"{t_name}::{(result.error or result.output)[:120]}"
                if err_sig == _consecutive_error_sig:
                    _consecutive_error_count += 1
                else:
                    _consecutive_error_sig = err_sig
                    _consecutive_error_count = 1
            if result.metadata:
                step.metadata.update(result.metadata)

            # If same error repeated N times, override tool message
            # with a hint so the LLM tries a different approach
            if _consecutive_error_count >= _CIRCUIT_BREAKER_THRESHOLD:
                hint = (
                    f"⚠️ CIRCUIT BREAKER: Tool '{t_name}' has failed "
                    f"{_consecutive_error_count} times in a row with the "
                    f"same error. DO NOT retry the same command. Either "
                    f"fix the root cause, try a completely different "
                    f"approach, or report the error to the user."
                )
                step.tool_message = ChatMessage.tool_result(
                    tc.id, f"{result.output}\n\n{hint}", name=t_name
                )
                logger.warning(
                    "Circuit breaker triggered: %s failed %d times",
                    t_name, _consecutive_error_count,
                )
            else:
                # Build tool result — include screenshot image if present
                tool_content: str | list = result.output
                if result.metadata.get("screenshot_base64"):
                    b64 = result.metadata["screenshot_base64"]
                    fmt = result.metadata.get("format", "png")
                    tool_content = [
                        {"type": "text", "text": result.output or "Screenshot attached."},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/{fmt};base64,{b64}",
                            },
                        },
                    ]
                step.tool_message = ChatMessage.tool_result(
                    tc.id, tool_content, name=t_name
                )

            if executor._on_step_complete:
                executor._on_step_complete(step)

            executor.config.fire_hook(HookAction.POST_RUN_COMMAND, {
                "tool_name": t_name,
                "result": result.output,
                "success": result.success,
            })

            if result.metadata.get("is_finish"):
                finish_result = result.output
            elif result.metadata.get("awaiting_answer"):
                finish_result = result.output

        if finish_nudge:
            _consecutive_finish_nudges += 1
            if _consecutive_finish_nudges >= 15:
                logger.error("Too many finish blocked users nudges (15). Allowing finish to pass.")
                executor._trajectory.termination_reason = TerminationReason.FINISH_TOOL
                return finish_result or finish_nudge

            nu = executor._trajectory.create_step(
                step_type=StepType.USER_INPUT,
                source=StepSource.SYSTEM,
            )
            nu.output = finish_nudge
            nu.mark_done(finish_nudge)
        else:
            _consecutive_finish_nudges = 0

        if finish_result is not None:
            executor._trajectory.termination_reason = TerminationReason.FINISH_TOOL
            return finish_result

        # ── Step 6: Checkpoint ──
        if executor.config.checkpoint_enabled and executor.config.checkpoint_dir:
            executor._save_checkpoint()
            await asyncio.sleep(0)

    else:
        # Max invocations reached
        executor._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
        logger.warning(f"Max invocations ({executor.config.max_invocations}) reached")

    if not last_text_response:
        if executor._trajectory.termination_reason == TerminationReason.NO_TOOL_CALL:
            return "[Error] Model stopped generating and returned an empty response without calling any tools."
        return executor._max_invocations_message("Max invocations reached.")
    if executor._trajectory.termination_reason == TerminationReason.MAX_INVOCATIONS:
        return executor._max_invocations_message(last_text_response)
    return last_text_response
