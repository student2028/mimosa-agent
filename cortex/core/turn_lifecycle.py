"""Shared turn setup, teardown, and post-turn memory pipeline for CascadeExecutor."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from typing import TYPE_CHECKING, Any

from cortex.config.settings import CascadeConfig, CascadeRunStatus
from cortex.core.prompt_builder import schedule_core_memory_extraction
from cortex.llm.message import ChatMessage
from cortex.memory.extractor import (
    store_behavior_observations,
    store_immediate_user_preference,
    store_question_observations,
)
from cortex.state.trajectory import CortexTrajectory, TerminationReason, TrajectoryType
from cortex.tools.base import StepSource, StepType

if TYPE_CHECKING:
    from cortex.core.engine import CascadeExecutor

logger = logging.getLogger(__name__)

_TERMINAL_FAILURES = frozenset({
    TerminationReason.ERROR,
    TerminationReason.USER_CANCELED,
    TerminationReason.SUPERSEDED,
})


def should_capture_automated_memories(
    trajectory: CortexTrajectory | None,
    config: CascadeConfig,
) -> bool:
    return (
        trajectory is not None
        and len(trajectory) > 1
        and config.memory_enabled
        and config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
        and trajectory.termination_reason not in _TERMINAL_FAILURES
    )


def should_capture_immediate_preference(
    history_messages: list[ChatMessage],
    config: CascadeConfig,
) -> bool:
    return (
        bool(history_messages)
        and config.memory_enabled
        and config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
    )


def begin_turn(
    executor: CascadeExecutor,
    user_input: str,
    active_files: list[str] | None,
    images: list[dict] | None,
) -> float:
    """Prepare executor state for a new user turn."""
    if executor._status == CascadeRunStatus.RUNNING:
        raise RuntimeError(
            "⚠️ 当前会话有任务正在运行，请稍候再发 (Executor is already running)"
        )

    executor._status = CascadeRunStatus.RUNNING
    executor._canceled = False
    executor._cancel_superseded = False

    if executor.config.prompt.token_target > 0:
        executor._total_prompt_tokens = 0
        executor._total_completion_tokens = 0
    executor._last_prompt_tokens = 0
    executor._last_completion_tokens = 0
    executor._todo_nudge_retries = 0
    executor._empty_retries = 0

    if executor._trajectory is None:
        executor._trajectory = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
    executor._trajectory.termination_reason = TerminationReason.UNSPECIFIED
    logger.info(
        "Starting cascade %s with model %s",
        executor._trajectory.id,
        executor.config.model,
    )
    executor._execution_context.metadata["conversation_id"] = executor._trajectory.id
    executor._execution_context.metadata["active_files"] = list(active_files or [])

    user_step = executor._trajectory.create_step(
        step_type=StepType.USER_INPUT,
        source=StepSource.USER_EXPLICIT,
    )
    user_step.output = user_input
    if images:
        user_step.metadata["images"] = images
    user_step.mark_done(user_input)

    if executor.config.checkpoint_enabled and executor.config.checkpoint_dir:
        executor._save_checkpoint()

    return time.time()


def finalize_turn(executor: CascadeExecutor, start_time: float) -> None:
    """Mark turn complete, log stats, and persist checkpoint."""
    executor._status = CascadeRunStatus.IDLE
    trajectory = executor._trajectory
    if trajectory is None:
        return

    elapsed = time.time() - start_time
    logger.info(
        "Cascade %s completed in %.1fs (%d steps, reason=%s, tokens=%d+%d)",
        trajectory.id,
        elapsed,
        len(trajectory),
        trajectory.termination_reason.value,
        executor._total_prompt_tokens,
        executor._total_completion_tokens,
    )

    if executor.config.checkpoint_enabled and executor.config.checkpoint_dir:
        executor._save_checkpoint()


def snapshot_turn_for_cleanup(
    executor: CascadeExecutor,
) -> tuple[
    CortexTrajectory | None,
    Any,
    CascadeConfig,
    str,
    list[ChatMessage],
]:
    """Immutable snapshot of turn state for async post-turn cleanup."""
    trajectory = executor._trajectory
    conv_text = ""
    history_messages: list[ChatMessage] = []
    try:
        if trajectory:
            conv_text = executor._build_conversation_text()
            history_messages = trajectory.build_message_history()
    except Exception:
        pass
    return (
        trajectory,
        executor.memory_manager,
        copy.deepcopy(executor.config),
        conv_text,
        history_messages,
    )


def run_post_turn_cleanup_sync(
    executor: CascadeExecutor,
    *,
    trajectory: CortexTrajectory | None = None,
    memory_manager=None,
    config: CascadeConfig | None = None,
    conv_text: str | None = None,
    history_messages: list[ChatMessage] | None = None,
) -> None:
    """Run post-turn memory work synchronously (blocking until complete)."""
    trajectory = trajectory if trajectory is not None else executor._trajectory
    memory_manager = memory_manager if memory_manager is not None else executor.memory_manager
    config = config if config is not None else executor.config

    if not trajectory or not memory_manager:
        return

    if history_messages is None:
        history_messages = trajectory.build_message_history()
    if conv_text is None:
        conv_text = executor._build_conversation_text()
        executor._execution_context.metadata["conversation_text"] = conv_text

    captured_immediate_preference = _capture_immediate_preference(
        history_messages, memory_manager, config, trajectory.id
    )
    _summarize_conversation_sync(
        executor, trajectory, memory_manager, config, conv_text
    )
    _capture_observations(trajectory, memory_manager, config)
    _save_and_prune(memory_manager)
    _schedule_core_memory_extraction(
        executor,
        trajectory,
        memory_manager,
        config,
        history_messages,
        captured_immediate_preference,
    )


async def run_post_turn_cleanup_async(
    executor: CascadeExecutor,
    *,
    trajectory: CortexTrajectory,
    memory_manager,
    config: CascadeConfig,
    conv_text: str,
    history_messages: list[ChatMessage],
) -> None:
    """Run post-turn memory work without blocking the caller."""
    try:
        if not trajectory or not memory_manager:
            return

        captured_immediate_preference = _capture_immediate_preference(
            history_messages, memory_manager, config, trajectory.id
        )
        await _summarize_conversation_async(
            executor, trajectory, memory_manager, config, conv_text
        )
        _capture_observations(trajectory, memory_manager, config)
        _save_and_prune(memory_manager)
        _schedule_core_memory_extraction(
            executor,
            trajectory,
            memory_manager,
            config,
            history_messages,
            captured_immediate_preference,
        )
    except Exception as e:
        logger.warning("Post-turn cleanup failed (non-fatal): %s", e)


def schedule_async_post_turn_cleanup(
    executor: CascadeExecutor,
    *,
    trajectory: CortexTrajectory | None,
    memory_manager,
    config: CascadeConfig,
    conv_text: str,
    history_messages: list[ChatMessage],
) -> None:
    """Fire-and-forget async cleanup with exception logging."""
    task = asyncio.create_task(
        run_post_turn_cleanup_async(
            executor,
            trajectory=trajectory,
            memory_manager=memory_manager,
            config=config,
            conv_text=conv_text,
            history_messages=history_messages,
        ),
        name=f"post-turn-{trajectory.id[:8] if trajectory else 'unknown'}",
    )
    task.add_done_callback(_log_background_task_exception)


def _capture_immediate_preference(
    history_messages: list[ChatMessage],
    memory_manager,
    config: CascadeConfig,
    conversation_id: str,
) -> bool:
    if not should_capture_immediate_preference(history_messages, config):
        return False
    try:
        return store_immediate_user_preference(
            history_messages,
            memory_manager,
            conversation_id=conversation_id,
        )
    except Exception as e:
        logger.warning("Immediate user preference capture failed (non-fatal): %s", e)
        return False


def _summarize_conversation_sync(
    executor: CascadeExecutor,
    trajectory: CortexTrajectory,
    memory_manager,
    config: CascadeConfig,
    conv_text: str,
) -> None:
    if not should_capture_automated_memories(trajectory, config) or not conv_text:
        return
    try:
        auto_mems = memory_manager.auto_summarize_conversation(
            conversation_text=conv_text,
            llm_client=executor._get_utility_llm_client(),
            model=config.effective_utility_model,
            conversation_id=trajectory.id,
            min_length=config.auto_memory_min_conversation_chars,
            max_input_chars=config.auto_memory_max_input_chars,
            max_items=config.auto_memory_max_items,
        )
        if auto_mems:
            logger.info("Auto-saved %d memories from conversation", len(auto_mems))
    except Exception as e:
        logger.warning("Auto-summarize failed (non-fatal): %s", e)


async def _summarize_conversation_async(
    executor: CascadeExecutor,
    trajectory: CortexTrajectory,
    memory_manager,
    config: CascadeConfig,
    conv_text: str,
) -> None:
    if not should_capture_automated_memories(trajectory, config) or not conv_text:
        return
    try:
        auto_mems = await memory_manager.auto_summarize_conversation_async(
            conversation_text=conv_text,
            llm_client=executor._get_utility_llm_client(),
            model=config.effective_utility_model,
            conversation_id=trajectory.id,
            min_length=config.auto_memory_min_conversation_chars,
            max_input_chars=config.auto_memory_max_input_chars,
            max_items=config.auto_memory_max_items,
        )
        if auto_mems:
            logger.info("Auto-saved %s memories from conversation", len(auto_mems))
    except Exception as e:
        logger.warning("Auto-summarize failed (non-fatal): %s", e)


def _capture_observations(
    trajectory: CortexTrajectory,
    memory_manager,
    config: CascadeConfig,
) -> None:
    if not should_capture_automated_memories(trajectory, config):
        return

    try:
        behavior_mems = store_behavior_observations(trajectory, memory_manager)
        if behavior_mems:
            logger.info("Captured %s workflow behavior memories", len(behavior_mems))
    except Exception as e:
        logger.warning("Behavior memory capture failed (non-fatal): %s", e)

    try:
        question_mems = store_question_observations(trajectory, memory_manager)
        if question_mems:
            logger.info("Captured %s question-focus memories", len(question_mems))
    except Exception as e:
        logger.warning("Question-focus memory capture failed (non-fatal): %s", e)


def _save_and_prune(memory_manager) -> None:
    memory_manager.save()
    try:
        pruned = memory_manager.prune()
        if pruned > 0:
            logger.info("Pruned %d old auto-generated memories", pruned)
    except Exception as e:
        logger.warning("Memory pruning failed: %s", e)


def _schedule_core_memory_extraction(
    executor: CascadeExecutor,
    trajectory: CortexTrajectory,
    memory_manager,
    config: CascadeConfig,
    history_messages: list[ChatMessage],
    captured_immediate_preference: bool,
) -> None:
    if (
        not memory_manager.core_memory
        or not should_capture_automated_memories(trajectory, config)
        or captured_immediate_preference
        or not history_messages
    ):
        return
    schedule_core_memory_extraction(
        messages=history_messages,
        memory_manager=memory_manager,
        config=config,
        get_utility_llm=executor._get_utility_llm_client,
    )


def _log_background_task_exception(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("Background task failed (non-fatal): %s", exc, exc_info=exc)
