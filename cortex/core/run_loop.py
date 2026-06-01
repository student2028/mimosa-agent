"""Core agent invocation loop (sync and async)."""

from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from cortex.config.settings import HookAction
from cortex.llm.client import CompletionResult
from cortex.llm.message import ChatMessage
from cortex.state.trajectory import CortexTrajectoryStep, TerminationReason
from cortex.tools.base import StepResult, StepSource, StepType

if TYPE_CHECKING:
    from cortex.core.engine import CascadeExecutor

logger = logging.getLogger(__name__)

CIRCUIT_BREAKER_THRESHOLD = 3
MAX_LENGTH_TRUNCATIONS = 15
MAX_FINISH_NUDGES = 15
EMPTY_NO_TOOL_MESSAGE = (
    "[Error] Model stopped generating and returned an empty response without tool calls."
)

# Read-only tools safe to run concurrently within one LLM turn.
CONCURRENT_SAFE_TOOLS = frozenset({
    "search_web",
    "read_url_content",
    "view_file",
    "list_directory",
    "grep_search",
    "run_command",
})

ToolBatchResult = tuple[int, StepResult, str | None]
NoToolAction = Literal["continue", "break"]


@dataclass
class LoopState:
    last_text_response: str = ""
    consecutive_error_sig: str | None = None
    consecutive_error_count: int = 0
    consecutive_length_truncations: int = 0
    consecutive_finish_nudges: int = 0


def _cancel_exit(executor: CascadeExecutor, last_text_response: str) -> str | None:
    if not executor._canceled:
        return None
    if executor._cancel_superseded:
        executor._trajectory.termination_reason = TerminationReason.SUPERSEDED
        return last_text_response or "Interrupted by a new message."
    executor._trajectory.termination_reason = TerminationReason.USER_CANCELED
    return last_text_response or "Canceled by user."


def _handle_cancelled_error(executor: CascadeExecutor, last_text_response: str) -> str | None:
    if not executor._canceled:
        return None
    if executor._cancel_superseded:
        executor._trajectory.termination_reason = TerminationReason.SUPERSEDED
        return last_text_response or "Interrupted by a new message."
    executor._trajectory.termination_reason = TerminationReason.USER_CANCELED
    return last_text_response or "Canceled by user."


def _record_completion_usage(executor: CascadeExecutor, completion: CompletionResult) -> None:
    executor._total_prompt_tokens += completion.usage.prompt_tokens
    executor._total_completion_tokens += completion.usage.completion_tokens
    if executor._on_llm_response:
        executor._on_llm_response(completion)
    executor._last_prompt_tokens = completion.usage.prompt_tokens
    executor._last_completion_tokens = completion.usage.completion_tokens


def _handle_no_tool_response(
    executor: CascadeExecutor,
    completion: CompletionResult,
    state: LoopState,
    invocation_count: int,
) -> NoToolAction:
    """Handle an LLM turn with no tool calls. Returns continue or break."""
    assistant_msg = completion.message
    state.last_text_response = assistant_msg.content or ""

    if completion.finish_reason == "length":
        state.consecutive_length_truncations += 1
        if state.consecutive_length_truncations >= MAX_LENGTH_TRUNCATIONS:
            logger.error(
                "Maximum consecutive length truncations reached (%d). Aborting loop.",
                MAX_LENGTH_TRUNCATIONS,
            )
            state.last_text_response = (
                "[Error] Maximum consecutive length truncations reached. "
                "Aborting to prevent infinite loop."
            )
            executor._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
            return "break"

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
        text_step.mark_done(state.last_text_response)
        return "continue"

    state.consecutive_length_truncations = 0

    if not state.last_text_response:
        empty_retries = getattr(executor, "_empty_retries", 0)
        if empty_retries < 2:
            executor._empty_retries = empty_retries + 1
            logger.warning(
                "Empty response from model (retry %d/2), retrying...",
                empty_retries + 1,
            )
            return "continue"
        executor._empty_retries = 0
    else:
        executor._empty_retries = 0

    todo_list = executor._execution_context.metadata.get("todo_list")
    if isinstance(todo_list, list):
        has_pending = any(t.get("status") in ("pending", "in_progress") for t in todo_list)
        if has_pending:
            todo_nudge_retries = getattr(executor, "_todo_nudge_retries", 0)
            if todo_nudge_retries < 3:
                executor._todo_nudge_retries = todo_nudge_retries + 1
                logger.warning(
                    "Agent returned NO_TOOL_CALL but has pending todos. "
                    "Nudging (retry %d/3).",
                    executor._todo_nudge_retries,
                )
                nudge_msg = (
                    "NUDGE: There are still pending or in_progress tasks in your todo list. "
                    "Please invoke the appropriate tool to execute the next task. Do not stop."
                )
                text_step = executor._trajectory.create_step(
                    step_type=StepType.USER_INPUT,
                    source=StepSource.SYSTEM,
                )
                text_step.output = nudge_msg
                text_step.mark_done(nudge_msg)
                return "continue"
            logger.warning(
                "Agent returned NO_TOOL_CALL with pending todos, but max nudge retries reached."
            )

    executor._trajectory.termination_reason = TerminationReason.NO_TOOL_CALL
    text_step = executor._trajectory.create_step(
        step_type=StepType.INFORM,
        source=StepSource.MODEL,
    )
    text_step.assistant_message = assistant_msg
    text_step.mark_done(state.last_text_response)
    return "break"


def _create_tool_steps(
    executor: CascadeExecutor,
    assistant_msg: ChatMessage,
    tool_calls: list,
) -> list[CortexTrajectoryStep]:
    steps: list[CortexTrajectoryStep] = []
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
    return steps


def _tool_pre_execution_checks(
    executor: CascadeExecutor,
    t_name: str,
    t_args: dict,
) -> StepResult | None:
    from cortex.extensions.hooks import detect_danger

    danger = detect_danger(t_name, t_args)
    if danger:
        logger.warning("DANGER DETECTED: %s — %s", t_name, danger)
        return StepResult.error_result(
            f"⛔ BLOCKED: {danger}. This command is too dangerous to auto-execute. "
            f"If the user explicitly requested this, use ask_user_question to confirm first."
        )

    if not executor.config.fire_hook(
        HookAction.PRE_RUN_COMMAND,
        {"tool_name": t_name, "arguments": t_args},
    ):
        return StepResult.error_result("Blocked by hook")

    return None


def _build_tool_result_message(
    tc,
    t_name: str,
    result: StepResult,
    *,
    circuit_breaker_active: bool,
    consecutive_error_count: int,
) -> ChatMessage:
    if circuit_breaker_active:
        hint = (
            f"⚠️ CIRCUIT BREAKER: Tool '{t_name}' has failed "
            f"{consecutive_error_count} times in a row with the "
            f"same error. DO NOT retry the same command. Either "
            f"fix the root cause, try a completely different "
            f"approach, or report the error to the user."
        )
        return ChatMessage.tool_result(tc.id, f"{result.output}\n\n{hint}", name=t_name)

    tool_content: str | list = result.output
    if result.metadata.get("screenshot_base64"):
        b64 = result.metadata["screenshot_base64"]
        fmt = result.metadata.get("format", "png")
        tool_content = [
            {"type": "text", "text": result.output or "Screenshot attached."},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/{fmt};base64,{b64}"},
            },
        ]
    return ChatMessage.tool_result(tc.id, tool_content, name=t_name)


def _process_tool_batch_results(
    executor: CascadeExecutor,
    tool_calls: list,
    steps: list[CortexTrajectoryStep],
    raw_results: list[ToolBatchResult],
    state: LoopState,
) -> tuple[str | None, str | None]:
    """Apply tool results to trajectory. Returns (finish_result, finish_nudge)."""
    finish_result: str | None = None
    finish_nudge: str | None = None

    for idx, result, nudge in sorted(raw_results, key=lambda x: x[0]):
        if nudge:
            finish_nudge = nudge

        step = steps[idx]
        tc = tool_calls[idx]
        t_name = tc.function.name

        if result.success:
            step.mark_done(result.output)
            state.consecutive_error_sig = None
            state.consecutive_error_count = 0
            logger.info("Tool %s succeeded: %s", t_name, (result.output or "")[:150])
        else:
            step.mark_error(result.error or result.output)
            err_sig = f"{t_name}::{(result.error or result.output)[:120]}"
            if err_sig == state.consecutive_error_sig:
                state.consecutive_error_count += 1
            else:
                state.consecutive_error_sig = err_sig
                state.consecutive_error_count = 1

        if result.metadata:
            step.metadata.update(result.metadata)

        circuit_breaker_active = state.consecutive_error_count >= CIRCUIT_BREAKER_THRESHOLD
        step.tool_message = _build_tool_result_message(
            tc,
            t_name,
            result,
            circuit_breaker_active=circuit_breaker_active,
            consecutive_error_count=state.consecutive_error_count,
        )
        if circuit_breaker_active:
            logger.warning(
                "Circuit breaker triggered: %s failed %d times",
                t_name,
                state.consecutive_error_count,
            )

        if executor._on_step_complete:
            executor._on_step_complete(step)

        executor.config.fire_hook(
            HookAction.POST_RUN_COMMAND,
            {
                "tool_name": t_name,
                "result": result.output,
                "success": result.success,
            },
        )

        if result.metadata.get("is_finish") or result.metadata.get("awaiting_answer"):
            finish_result = result.output

    return finish_result, finish_nudge


def _handle_finish_outcome(
    executor: CascadeExecutor,
    state: LoopState,
    finish_result: str | None,
    finish_nudge: str | None,
) -> str | None:
    if finish_nudge:
        state.consecutive_finish_nudges += 1
        if state.consecutive_finish_nudges >= MAX_FINISH_NUDGES:
            logger.error("Too many finish blocked users nudges (%d). Allowing finish to pass.", MAX_FINISH_NUDGES)
            executor._trajectory.termination_reason = TerminationReason.FINISH_TOOL
            return finish_result or finish_nudge

        nu = executor._trajectory.create_step(
            step_type=StepType.USER_INPUT,
            source=StepSource.SYSTEM,
        )
        nu.output = finish_nudge
        nu.mark_done(finish_nudge)
    else:
        state.consecutive_finish_nudges = 0

    if finish_result is not None:
        executor._trajectory.termination_reason = TerminationReason.FINISH_TOOL
        return finish_result

    return None


def _finalize_loop(executor: CascadeExecutor, state: LoopState) -> str:
    if not state.last_text_response:
        if executor._trajectory.termination_reason == TerminationReason.NO_TOOL_CALL:
            return EMPTY_NO_TOOL_MESSAGE
    if executor._trajectory.termination_reason == TerminationReason.MAX_INVOCATIONS:
        return state.last_text_response or "Max invocations reached."
    return state.last_text_response


def _execute_tools_sync(
    executor: CascadeExecutor,
    tool_calls: list,
    steps: list[CortexTrajectoryStep],
) -> list[ToolBatchResult]:
    def _exec_one(idx: int) -> ToolBatchResult:
        tc = tool_calls[idx]
        step = steps[idx]
        t_name = tc.function.name
        t_args = tc.function.parsed_arguments()

        blocked = _tool_pre_execution_checks(executor, t_name, t_args)
        if blocked is not None:
            return idx, blocked, None

        allowed, hook_err = executor._run_stop_hook_block(t_name, t_args)
        if not allowed:
            return idx, StepResult(output=hook_err, success=False, error=hook_err), None

        step.mark_running()
        if executor._on_step_start:
            executor._on_step_start(step)

        logger.info(
            "Executing tool (sync): %s args=%s",
            t_name,
            json.dumps(t_args, ensure_ascii=False)[:200],
        )
        result = executor._execute_tool(t_name, t_args)
        result, nudge = executor._apply_token_budget_to_finish_result(t_name, result)
        return idx, result, nudge

    use_concurrent = (
        len(tool_calls) > 1
        and all(tc.function.name in CONCURRENT_SAFE_TOOLS for tc in tool_calls)
    )
    raw_results: list[ToolBatchResult] = []

    if use_concurrent:
        logger.info("Executing %d read-only tools concurrently", len(tool_calls))
        max_workers = min(len(tool_calls), 8)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_exec_one, i): i for i in range(len(tool_calls))}
            for future in as_completed(futures):
                if executor._canceled:
                    for pending in futures:
                        pending.cancel()
                    break
                raw_results.append(future.result())
    else:
        logger.info("Executing %d tools sequentially to preserve causality", len(tool_calls))
        for i in range(len(tool_calls)):
            if executor._canceled:
                break
            raw_results.append(_exec_one(i))

    return raw_results


async def _execute_tools_async(
    executor: CascadeExecutor,
    tool_calls: list,
    steps: list[CortexTrajectoryStep],
) -> list[ToolBatchResult]:
    async def _exec_one(idx: int) -> ToolBatchResult:
        tc = tool_calls[idx]
        step = steps[idx]
        t_name = tc.function.name
        t_args = tc.function.parsed_arguments()

        blocked = _tool_pre_execution_checks(executor, t_name, t_args)
        if blocked is not None:
            return idx, blocked, None

        allowed, hook_err = await asyncio.to_thread(
            executor._run_stop_hook_block, t_name, t_args
        )
        if not allowed:
            return idx, StepResult(output=hook_err, success=False, error=hook_err), None

        step.mark_running()
        if executor._on_step_start:
            executor._on_step_start(step)

        logger.info(
            "Executing tool (async): %s args=%s",
            t_name,
            json.dumps(t_args, ensure_ascii=False)[:200],
        )
        result = await executor._execute_tool_async(t_name, t_args)
        result, nudge = executor._apply_token_budget_to_finish_result(t_name, result)
        return idx, result, nudge

    use_concurrent = (
        len(tool_calls) > 1
        and all(tc.function.name in CONCURRENT_SAFE_TOOLS for tc in tool_calls)
    )
    raw_results: list[ToolBatchResult] = []

    if use_concurrent:
        logger.info("Executing %d read-only tools concurrently (async)", len(tool_calls))
        tasks = [asyncio.create_task(_exec_one(i)) for i in range(len(tool_calls))]
        for task in tasks:
            executor._current_tasks.add(task)
        try:
            gathered = await asyncio.gather(*tasks, return_exceptions=True)
            for item in gathered:
                if isinstance(item, BaseException):
                    if isinstance(item, (asyncio.CancelledError, KeyboardInterrupt)) and executor._canceled:
                        break
                    raise item
                raw_results.append(item)
        finally:
            for task in tasks:
                executor._current_tasks.discard(task)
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

    return raw_results


def _run_tool_turn_sync(
    executor: CascadeExecutor,
    assistant_msg: ChatMessage,
    state: LoopState,
) -> str | None:
    state.consecutive_length_truncations = 0
    tool_calls = assistant_msg.tool_calls
    steps = _create_tool_steps(executor, assistant_msg, tool_calls)
    raw_results = _execute_tools_sync(executor, tool_calls, steps)
    finish_result, finish_nudge = _process_tool_batch_results(
        executor, tool_calls, steps, raw_results, state
    )
    early = _handle_finish_outcome(executor, state, finish_result, finish_nudge)
    if early is not None:
        return early

    if executor.config.checkpoint_enabled and executor.config.checkpoint_dir:
        executor._save_checkpoint()
    return None


async def _run_tool_turn_async(
    executor: CascadeExecutor,
    assistant_msg: ChatMessage,
    state: LoopState,
) -> str | None:
    state.consecutive_length_truncations = 0
    tool_calls = assistant_msg.tool_calls
    steps = _create_tool_steps(executor, assistant_msg, tool_calls)
    raw_results = await _execute_tools_async(executor, tool_calls, steps)
    finish_result, finish_nudge = _process_tool_batch_results(
        executor, tool_calls, steps, raw_results, state
    )
    early = _handle_finish_outcome(executor, state, finish_result, finish_nudge)
    if early is not None:
        return early

    if executor.config.checkpoint_enabled and executor.config.checkpoint_dir:
        executor._save_checkpoint()
        await asyncio.sleep(0)
    return None


def run_loop(executor: CascadeExecutor, user_input: str, active_files: list[str] | None) -> str:
    """Sync core Agent loop."""
    state = LoopState()
    invocation_count = 0

    while invocation_count < executor.config.max_invocations:
        if (exit_msg := _cancel_exit(executor, state.last_text_response)) is not None:
            return exit_msg

        invocation_count += 1
        logger.debug("Invocation %d/%d", invocation_count, executor.config.max_invocations)

        messages = executor._build_prompt(user_input, active_files)
        tools = executor.tool_registry.get_openai_tools(
            exclude=executor.config.disabled_tools,
            include=executor.config.allowed_tools,
        )

        try:
            completion = executor._call_llm(messages, tools)
        except asyncio.CancelledError:
            if (exit_msg := _handle_cancelled_error(executor, state.last_text_response)) is not None:
                return exit_msg
            raise

        _record_completion_usage(executor, completion)
        assistant_msg = completion.message

        if not assistant_msg.has_tool_calls():
            action = _handle_no_tool_response(executor, completion, state, invocation_count)
            if action == "continue":
                continue
            break

        if (early := _run_tool_turn_sync(executor, assistant_msg, state)) is not None:
            return early

    else:
        executor._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
        logger.warning("Max invocations (%d) reached", executor.config.max_invocations)

    return _finalize_loop(executor, state)


async def run_loop_async(
    executor: CascadeExecutor, user_input: str, active_files: list[str] | None
) -> str:
    """Async variant of the core Agent loop."""
    state = LoopState()
    invocation_count = 0

    while invocation_count < executor.config.max_invocations:
        if (exit_msg := _cancel_exit(executor, state.last_text_response)) is not None:
            return exit_msg

        invocation_count += 1
        logger.debug("Invocation %d/%d", invocation_count, executor.config.max_invocations)

        messages = await executor._build_prompt_async(user_input, active_files)
        tools = executor.tool_registry.get_openai_tools(
            exclude=executor.config.disabled_tools,
            include=executor.config.allowed_tools,
        )

        try:
            completion = await executor._call_llm_async(messages, tools)
        except asyncio.CancelledError:
            if (exit_msg := _handle_cancelled_error(executor, state.last_text_response)) is not None:
                return exit_msg
            raise

        _record_completion_usage(executor, completion)
        assistant_msg = completion.message

        if not assistant_msg.has_tool_calls():
            action = _handle_no_tool_response(executor, completion, state, invocation_count)
            if action == "continue":
                continue
            break

        if (early := await _run_tool_turn_async(executor, assistant_msg, state)) is not None:
            return early

    else:
        executor._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
        logger.warning("Max invocations (%d) reached", executor.config.max_invocations)

    return _finalize_loop(executor, state)
