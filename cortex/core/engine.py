"""
Cortex Engine — CascadeExecutor, the heart of the Agent loop.

Implements the core component/executors.CascadeExecutor, implementing:
  1. User input → Build prompt → Call LLM → Parse tool calls → Execute → Record → Loop
  2. Token budget management for context window
  3. Checkpoint/resume for crash recovery
  4. Lifecycle hooks at each stage
  5. Structured logging with timing
  6. Graceful termination on multiple conditions
  7. Prompt section assembly (system + memory + tools + history + user)

This is a production-grade implementation, not a toy.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
import time

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable


from cortex.config.settings import (
    CascadeConfig,
    CascadeRunStatus,
    HookAction,
)
from cortex.core.errors import friendly_error_message
from cortex.core.registration import register_default_tools, register_mcp_tools, register_mcp_tools_from_config
from cortex.core import llm_invoke, prompt_builder, token_budget, tool_runner
from cortex.core import checkpoint, run_loop
from cortex.core.prompt_builder import schedule_core_memory_extraction
from cortex.llm.budget import append_marathon_budget_to_messages
from cortex.llm.client import CompletionResult, LLMClient
from cortex.llm.message import ChatMessage, Role, ToolCall
from cortex.memory.extractor import (
    extract_session_memories,
    store_behavior_observations,
    store_immediate_user_preference,
    store_question_observations,
)
from cortex.memory.manager import MemoryManager, compact_tool_results_for_llm
from cortex.tools.base import ExecutionContext, StepResult, StepSource, StepStatus, StepType
from cortex.tools.registry import ToolRegistry
from cortex.state.trajectory import (
    CortexTrajectory,
    CortexTrajectoryStep,
    TerminationReason,
    TrajectoryType,
)

logger = logging.getLogger(__name__)


class CascadeExecutor:
    """
    Core Agent execution engine.

    This is the Python equivalent of the CascadeExecutor.
    It orchestrates the complete Agent loop:

    ```
    User Input
        ↓
    Build System Prompt (with section overrides)
        ↓
    Inject Memories (SYSTEM-RETRIEVED-MEMORY)
        ↓
    Append Tool Definitions
        ↓
    Append Conversation History (from trajectory)
        ↓
    Call LLM (streaming or non-streaming)
        ↓
    Parse Response (native tool calls, or Hermes/XML fallback)
        ↓
    ┌─ If tool calls → Execute each tool → Record step → Loop back
    │  (with pre/post hooks firing at each stage)
    └─ If no tool calls → Return text response → Terminate
    ```

    Termination occurs when:
    - LLM returns text without tool calls (NO_TOOL_CALL)
    - Max invocations reached (MAX_INVOCATIONS)
    - Finish tool is called (FINISH_TOOL)
    - User cancels (USER_CANCELED)
    - Unrecoverable error (ERROR)
    """

    def __init__(
        self,
        config: CascadeConfig,
        tool_registry: ToolRegistry,
        memory_manager: MemoryManager | None = None,
        llm_client: LLMClient | None = None,
        on_step_start: Callable[[CortexTrajectoryStep], None] | None = None,
        on_step_complete: Callable[[CortexTrajectoryStep], None] | None = None,
        on_llm_response: Callable[[CompletionResult], None] | None = None,
        on_llm_chunk: Callable[[str, Any], None] | None = None,
    ) -> None:
        self.config = config
        self.tool_registry = tool_registry
        self.memory_manager = memory_manager
        self.llm_client = llm_client or self._create_llm_client()

        # Callbacks for UI integration
        self._on_step_start = on_step_start
        self._on_step_complete = on_step_complete
        self._on_llm_response = on_llm_response
        self._on_llm_chunk = on_llm_chunk


        # State
        self._status = CascadeRunStatus.IDLE
        self._canceled = False
        self._cancel_superseded = False  # True when cancel() was for a new request, not user stop
        self._trajectory: CortexTrajectory | None = None
        self._terminal = None  # StatefulTerminal (lazy init)
        self._execution_context = self._create_execution_context()
        self.child_executors: list['CascadeExecutor'] = []
        self._current_tasks = set()

        # Mode profile
        from cortex.prompt.modes import get_mode_profile, CascadeMode
        self._mode_profile = get_mode_profile(config.mode, config.workspace_paths)

        # Statistics
        self._total_prompt_tokens = 0
        self._total_completion_tokens = 0
        self._last_prompt_tokens = 0
        self._last_completion_tokens = 0
        self._last_compaction_flush_fingerprint: str | None = None
        self.__utility_llm_client: LLMClient | None = None  # lazy init
        self._llm_invocation_seq: int = 0  # Per-executor LLM invocation counter.

    @property
    def status(self) -> CascadeRunStatus:
        return self._status

    @property
    def mode(self) -> str:
        return self.config.mode

    def set_mode(self, mode: str) -> None:
        """Switch agent mode (ask/plan/code). Takes effect on next LLM call."""
        from cortex.prompt.modes import get_mode_profile
        self.config.mode = mode
        self._mode_profile = get_mode_profile(mode, self.config.workspace_paths)
        logger.info(f"Mode switched to: {self._mode_profile.mode_name}")

    @property
    def trajectory(self) -> CortexTrajectory | None:
        return self._trajectory

    def cancel(self, *, superseded: bool = False) -> None:
        """Request cancellation of the current run.

        ``superseded=True`` when a new message replaces this turn (same session);
        ``False`` for explicit user stop via /cancel API.
        """
        self._cancel_superseded = superseded
        self._canceled = True
        self._status = CascadeRunStatus.CANCELING
        logger.info(
            "Cancellation requested (%s)",
            "superseded by new turn" if superseded else "user",
        )
        for task in list(self._current_tasks):
            try:
                task.cancel()
            except Exception as e:
                logger.warning(f"Failed to cancel task: {e}")
                
        for child in self.child_executors:
            try:
                child.cancel(superseded=superseded)
            except Exception as e:
                logger.warning(f"Failed to cancel child executor: {e}")

    def _max_invocations_message(self, default_message: str) -> str:
        return default_message



    def execute(
        self,
        user_input: str,
        active_files: list[str] | None = None,
        images: list[dict] | None = None,
    ) -> str:
        """
        Execute the full Agent loop for a user input.

        Returns the final text response from the Agent.
        This is the main entry point, equivalent to CascadeExecutor.Execute() in Go.

        Args:
            user_input: The text message from the user.
            active_files: Optional list of active file paths for context.
            images: Optional list of image dicts with 'base64' and 'mime' keys
                    for multimodal messages.
        """
        if self._status == CascadeRunStatus.RUNNING:
            raise RuntimeError("⚠️ 当前会话有任务正在运行，请稍候再发 (Executor is already running)")

        self._status = CascadeRunStatus.RUNNING
        self._canceled = False
        self._cancel_superseded = False
        start_time = time.time()

        if self.config.prompt.token_target > 0:
            self._total_prompt_tokens = 0
            self._total_completion_tokens = 0
        self._last_prompt_tokens = 0
        self._last_completion_tokens = 0
        self._todo_nudge_retries = 0
        self._empty_retries = 0

        # Reuse existing trajectory (same chat), or create on first turn
        if self._trajectory is None:
            self._trajectory = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        self._trajectory.termination_reason = TerminationReason.UNSPECIFIED
        logger.info(f"Starting cascade {self._trajectory.id} with model {self.config.model}")
        self._execution_context.metadata["conversation_id"] = self._trajectory.id
        self._execution_context.metadata["active_files"] = list(active_files or [])

        # Record user input step (store images in metadata for trajectory replay)
        user_step = self._trajectory.create_step(
            step_type=StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        user_step.output = user_input
        if images:
            user_step.metadata["images"] = images
        user_step.mark_done(user_input)
        
        # Save a proactive pre-execution checkpoint so if we crash immediately, the session is persisted
        if self.config.checkpoint_enabled and self.config.checkpoint_dir:
            self._save_checkpoint()

        try:
            result = self._run_loop(user_input, active_files)
        except Exception as e:
            self._trajectory.termination_reason = TerminationReason.ERROR
            logger.error(f"Cascade failed: {e}", exc_info=True)
            result = friendly_error_message(e)
        finally:
            self._status = CascadeRunStatus.IDLE
            elapsed = time.time() - start_time
            logger.info(
                f"Cascade {self._trajectory.id} completed in {elapsed:.1f}s "
                f"({len(self._trajectory)} steps, "
                f"reason={self._trajectory.termination_reason.value}, "
                f"tokens={self._total_prompt_tokens}+{self._total_completion_tokens})"
            )

            # Save checkpoint
            if self.config.checkpoint_enabled and self.config.checkpoint_dir:
                self._save_checkpoint()

            # Auto-summarize conversation into memories
            captured_immediate_preference = False
            history_messages: list[ChatMessage] = []
            if self._trajectory:
                history_messages = self._trajectory.build_message_history()
            if (
                self.memory_manager
                and history_messages
                and self.config.memory_enabled
                and self.config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
            ):
                try:
                    captured_immediate_preference = store_immediate_user_preference(
                        history_messages,
                        self.memory_manager,
                        conversation_id=self._trajectory.id,
                    )
                except Exception as e:
                    logger.warning("Immediate user preference capture failed (non-fatal): %s", e)

            if (
                self.memory_manager
                and self._trajectory
                and len(self._trajectory) > 1
                and self.config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
                and self._trajectory.termination_reason not in (
                    TerminationReason.ERROR,
                    TerminationReason.USER_CANCELED,
                    TerminationReason.SUPERSEDED,
                )
            ):
                try:
                    conv_text = self._build_conversation_text()
                    self._execution_context.metadata["conversation_text"] = conv_text
                    if conv_text:
                        auto_mems = self.memory_manager.auto_summarize_conversation(
                            conversation_text=conv_text,
                            llm_client=self._get_utility_llm_client(),
                            model=self.config.effective_utility_model,
                            conversation_id=self._trajectory.id,
                            min_length=self.config.auto_memory_min_conversation_chars,
                            max_input_chars=self.config.auto_memory_max_input_chars,
                            max_items=self.config.auto_memory_max_items,
                        )
                        if auto_mems:
                            logger.info(f"Auto-saved {len(auto_mems)} memories from conversation")
                except Exception as e:
                    logger.warning(f"Auto-summarize failed (non-fatal): {e}")

            if (
                self.memory_manager
                and self._trajectory
                and len(self._trajectory) > 1
                and self.config.memory_enabled
                and self.config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
                and self._trajectory.termination_reason not in (
                    TerminationReason.ERROR,
                    TerminationReason.USER_CANCELED,
                    TerminationReason.SUPERSEDED,
                )
            ):
                try:
                    behavior_mems = store_behavior_observations(
                        self._trajectory,
                        self.memory_manager,
                    )
                    if behavior_mems:
                        logger.info(
                            "Captured %s workflow behavior memories",
                            len(behavior_mems),
                        )
                except Exception as e:
                    logger.warning("Behavior memory capture failed (non-fatal): %s", e)

            if (
                self.memory_manager
                and self._trajectory
                and len(self._trajectory) > 1
                and self.config.memory_enabled
                and self.config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
                and self._trajectory.termination_reason not in (
                    TerminationReason.ERROR,
                    TerminationReason.USER_CANCELED,
                    TerminationReason.SUPERSEDED,
                )
            ):
                try:
                    question_mems = store_question_observations(
                        self._trajectory,
                        self.memory_manager,
                    )
                    if question_mems:
                        logger.info(
                            "Captured %s question-focus memories",
                            len(question_mems),
                        )
                except Exception as e:
                    logger.warning("Question-focus memory capture failed (non-fatal): %s", e)

            # Save memories
            if self.memory_manager:
                self.memory_manager.save()
                
                # Auto-prune old cascade memories to prevent unbounded growth
                try:
                    pruned = self.memory_manager.prune()
                    if pruned > 0:
                        logger.info(f"Pruned {pruned} old auto-generated memories")
                except Exception as e:
                    logger.warning(f"Memory pruning failed: {e}")

            if (
                self.memory_manager
                and self.memory_manager.core_memory
                and self._trajectory
                and len(self._trajectory) > 1
                and self.config.memory_enabled
                and self.config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
                and self._trajectory.termination_reason
                not in (
                    TerminationReason.ERROR,
                    TerminationReason.USER_CANCELED,
                    TerminationReason.SUPERSEDED,
                )
                and not captured_immediate_preference
            ):
                if history_messages:
                    schedule_core_memory_extraction(
                        messages=history_messages,
                        memory_manager=self.memory_manager,
                        config=self.config,
                        get_utility_llm=self._get_utility_llm_client,
                    )

        return result

    async def execute_async(
        self,
        user_input: str,
        active_files: list[str] | None = None,
        images: list[dict] | None = None,
    ) -> str:
        """
        Native async execution path used by the FastAPI server.

        This removes the old server-side thread bridge by letting the request
        lifecycle await the engine directly. Individual blocking tools still use
        their own async fallbacks when needed, but the entire conversation loop
        no longer monopolizes one dedicated server thread.

        Args:
            user_input: The text message from the user.
            active_files: Optional list of active file paths for context.
            images: Optional list of image dicts with 'base64' and 'mime' keys
                    for multimodal messages.
        """
        if self._status == CascadeRunStatus.RUNNING:
            raise RuntimeError("⚠️ 当前会话有任务正在运行，请稍候再发 (Executor is already running)")

        self._status = CascadeRunStatus.RUNNING
        self._canceled = False
        self._cancel_superseded = False
        start_time = time.time()

        if self.config.prompt.token_target > 0:
            self._total_prompt_tokens = 0
            self._total_completion_tokens = 0
        self._last_prompt_tokens = 0
        self._last_completion_tokens = 0
        self._todo_nudge_retries = 0
        self._empty_retries = 0

        if self._trajectory is None:
            self._trajectory = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        self._trajectory.termination_reason = TerminationReason.UNSPECIFIED
        logger.info(f"Starting cascade {self._trajectory.id} with model {self.config.model}")
        self._execution_context.metadata["conversation_id"] = self._trajectory.id
        self._execution_context.metadata["active_files"] = list(active_files or [])

        user_step = self._trajectory.create_step(
            step_type=StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        user_step.output = user_input
        if images:
            user_step.metadata["images"] = images
        user_step.mark_done(user_input)

        # Save a proactive pre-execution checkpoint so if we crash immediately,
        # the newest user turn is still resumable after restart.
        if self.config.checkpoint_enabled and self.config.checkpoint_dir:
            self._save_checkpoint()

        try:
            result = await self._run_loop_async(user_input, active_files)
        except Exception as e:
            self._trajectory.termination_reason = TerminationReason.ERROR
            logger.error(f"Cascade failed: {e}", exc_info=True)
            result = friendly_error_message(e)
        finally:
            self._status = CascadeRunStatus.IDLE
            elapsed = time.time() - start_time
            logger.info(
                f"Cascade {self._trajectory.id} completed in {elapsed:.1f}s "
                f"({len(self._trajectory)} steps, "
                f"reason={self._trajectory.termination_reason.value}, "
                f"tokens={self._total_prompt_tokens}+{self._total_completion_tokens})"
            )

            # Checkpoint is fast (local JSON write) — keep synchronous
            if self.config.checkpoint_enabled and self.config.checkpoint_dir:
                self._save_checkpoint()

            # ── Fire-and-forget post-processing ──
            # Snapshot all turn-specific data NOW — before the executor can be
            # reused for a new turn.  The background task receives immutable
            # copies, eliminating cross-turn race conditions.
            _snapshot_trajectory = self._trajectory
            _snapshot_memory = self.memory_manager
            _snapshot_config = copy.deepcopy(self.config)
            _snapshot_conv_text = ""
            _snapshot_history: list[ChatMessage] = []
            try:
                _snapshot_conv_text = self._build_conversation_text() if _snapshot_trajectory else ""
                if _snapshot_trajectory:
                    _snapshot_history = _snapshot_trajectory.build_message_history()
            except Exception:
                pass

            asyncio.create_task(
                self._post_turn_cleanup_async(
                    trajectory=_snapshot_trajectory,
                    memory_manager=_snapshot_memory,
                    config=_snapshot_config,
                    conv_text=_snapshot_conv_text,
                    history_messages=_snapshot_history,
                ),
                name=f"post-turn-{_snapshot_trajectory.id[:8] if _snapshot_trajectory else 'unknown'}",
            )

        return result

    async def _post_turn_cleanup_async(
        self,
        *,
        trajectory: "CortexTrajectory",
        memory_manager,
        config,
        conv_text: str,
        history_messages: list[ChatMessage],
    ) -> None:
        """Background post-turn cleanup: memory extraction, pruning, etc.

        Runs as a fire-and-forget task so the SSE DONE event is not delayed.
        All parameters are frozen snapshots from the completed turn — the
        method never reads self._trajectory or other mutable executor state,
        so it's safe to run concurrently with a new turn on the same executor.
        """
        try:
            if not trajectory or not memory_manager:
                return

            should_extract = (
                len(trajectory) > 1
                and config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
                and trajectory.termination_reason
                not in (
                    TerminationReason.ERROR,
                    TerminationReason.USER_CANCELED,
                    TerminationReason.SUPERSEDED,
                )
            )

            # 1. Auto-summarize conversation → LLM call (slowest part)
            if should_extract and conv_text:
                try:
                    auto_mems = await memory_manager.auto_summarize_conversation_async(
                        conversation_text=conv_text,
                        llm_client=self._get_utility_llm_client(),
                        model=config.effective_utility_model,
                        conversation_id=trajectory.id,
                        min_length=config.auto_memory_min_conversation_chars,
                        max_input_chars=config.auto_memory_max_input_chars,
                        max_items=config.auto_memory_max_items,
                    )
                    if auto_mems:
                        logger.info(
                            "Auto-saved %s memories from conversation", len(auto_mems)
                        )
                except Exception as e:
                    logger.warning("Auto-summarize failed (non-fatal): %s", e)

            # 2. Behavior observations
            if should_extract and config.memory_enabled:
                try:
                    behavior_mems = store_behavior_observations(
                        trajectory,
                        memory_manager,
                    )
                    if behavior_mems:
                        logger.info(
                            "Captured %s workflow behavior memories",
                            len(behavior_mems),
                        )
                except Exception as e:
                    logger.warning("Behavior memory capture failed (non-fatal): %s", e)

            # 3. Question observations
            if should_extract and config.memory_enabled:
                try:
                    question_mems = store_question_observations(
                        trajectory,
                        memory_manager,
                    )
                    if question_mems:
                        logger.info(
                            "Captured %s question-focus memories",
                            len(question_mems),
                        )
                except Exception as e:
                    logger.warning("Question-focus memory capture failed (non-fatal): %s", e)

            # 4. Immediate user preference
            captured_immediate_preference = False
            if (
                history_messages
                and config.memory_enabled
                and config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
            ):
                try:
                    captured_immediate_preference = store_immediate_user_preference(
                        history_messages,
                        memory_manager,
                        conversation_id=trajectory.id,
                    )
                except Exception as e:
                    logger.warning(
                        "Immediate user preference capture failed (non-fatal): %s", e
                    )

            # 5. Save & prune
            memory_manager.save()
            try:
                pruned = memory_manager.prune()
                if pruned > 0:
                    logger.info(f"Pruned {pruned} old auto-generated memories")
            except Exception as e:
                logger.warning(f"Memory pruning failed: {e}")

            # 6. Core memory extraction
            if (
                memory_manager.core_memory
                and trajectory
                and len(trajectory) > 1
                and config.memory_enabled
                and config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES")
                and trajectory.termination_reason
                not in (
                    TerminationReason.ERROR,
                    TerminationReason.USER_CANCELED,
                    TerminationReason.SUPERSEDED,
                )
                and not captured_immediate_preference
            ):
                if history_messages:
                    schedule_core_memory_extraction(
                        messages=history_messages,
                        memory_manager=memory_manager,
                        config=config,
                        get_utility_llm=self._get_utility_llm_client,
                    )

        except Exception as e:
            logger.warning("Post-turn cleanup failed (non-fatal): %s", e)

    def _run_loop(self, user_input: str, active_files: list[str] | None) -> str:
        return run_loop.run_loop(self, user_input, active_files)

    async def _run_loop_async(self, user_input: str, active_files: list[str] | None) -> str:
        return await run_loop.run_loop_async(self, user_input, active_files)

    def _resolve_skills(self) -> list:
        return prompt_builder.resolve_skills(self)

    def _uses_final_system_prompt_override(self) -> bool:
        return prompt_builder.uses_final_system_prompt_override(self)

    def _build_prompt(self, user_input: str, active_files: list[str] | None) -> list[ChatMessage]:
        return prompt_builder.build_prompt(self, user_input, active_files)

    async def _build_prompt_async(self, user_input: str, active_files: list[str] | None) -> list[ChatMessage]:
        return await prompt_builder.build_prompt_async(self, user_input, active_files)

    def _apply_token_budget(self, messages: list[ChatMessage]) -> list[ChatMessage]:
        return token_budget.apply_token_budget(self, messages)

    async def _apply_token_budget_async(self, messages: list[ChatMessage]) -> list[ChatMessage]:
        return await token_budget.apply_token_budget_async(self, messages)

    def _maybe_flush_memories_before_compaction(self, messages: list[ChatMessage], *, max_tokens: int, max_output_tokens: int) -> None:
        token_budget.maybe_flush_memories_before_compaction(self, messages, max_tokens=max_tokens, max_output_tokens=max_output_tokens)

    async def _maybe_flush_memories_before_compaction_async(self, messages: list[ChatMessage], *, max_tokens: int, max_output_tokens: int) -> None:
        await token_budget.maybe_flush_memories_before_compaction_async(self, messages, max_tokens=max_tokens, max_output_tokens=max_output_tokens)

    def _should_flush_memories_before_compaction(self, messages: list[ChatMessage], max_tokens: int, max_output_tokens: int) -> bool:
        return token_budget.should_flush_memories_before_compaction(self, messages, max_tokens, max_output_tokens)

    def _build_compaction_flush_text(self, messages: list[ChatMessage]) -> str:
        return token_budget.build_compaction_flush_text(messages)

    def _maybe_write_prompt_snapshot(self, messages: list[ChatMessage], tools: list[dict]) -> None:
        checkpoint.write_prompt_snapshot(self, messages, tools)

    def _call_llm(self, messages: list[ChatMessage], tools: list[dict]) -> CompletionResult:
        return llm_invoke.call_llm(self, messages, tools)

    async def _call_llm_async(self, messages: list[ChatMessage], tools: list[dict]) -> CompletionResult:
        return await llm_invoke.call_llm_async(self, messages, tools)

    def _execute_tool(self, tool_name: str, arguments: dict[str, Any]) -> StepResult:
        return tool_runner.execute_tool(self, tool_name, arguments)

    async def _execute_tool_async(self, tool_name: str, arguments: dict[str, Any]) -> StepResult:
        return await tool_runner.execute_tool_async(self, tool_name, arguments)

    def _resolve_step_type(self, tool_name: str) -> StepType:
        """Resolve tool name to StepType enum."""
        try:
            return StepType(tool_name)
        except ValueError:
            return StepType.MCP_TOOL  # Unknown tools treated as MCP tools

    def _create_llm_client(self) -> LLMClient:
        """Create the LLM client from config."""
        return LLMClient(
            api_key=self.config.api_key,
            api_base=self.config.api_base,
            default_model=self.config.model,
            timeout=self.config.step_timeout_seconds,
        )

    def _get_utility_llm_client(self) -> LLMClient:
        """Get the LLM client for utility tasks (memory summarization, context compaction).

        If utility_api_base/utility_api_key are configured (different provider),
        returns a separate client. Otherwise falls back to the main llm_client.
        """
        if not self.config.utility_api_base and not self.config.utility_api_key:
            return self.llm_client

        if self.__utility_llm_client is None:
            self.__utility_llm_client = LLMClient(
                api_key=self.config.utility_api_key or self.config.api_key,
                api_base=self.config.utility_api_base or self.config.api_base,
                default_model=self.config.effective_utility_model,
                timeout=self.config.step_timeout_seconds,
            )
            logger.info(
                "Utility LLM client created: model=%s, api_base=%s",
                self.config.effective_utility_model,
                self.config.utility_api_base or self.config.api_base,
            )
        return self.__utility_llm_client

    def _create_execution_context(self) -> ExecutionContext:
        """Create the execution context for tool handlers."""
        # Lazily initialize the shared terminal (PTY session)
        if self._terminal is None:
            from cortex.utils.terminal import StatefulTerminal
            cwd = self.config.workdir or (self.config.workspace_paths[0] if self.config.workspace_paths else os.getcwd())
            try:
                self._terminal = StatefulTerminal(cwd)
                logger.info(f"StatefulTerminal initialized (id={self._terminal.id}, cwd={cwd})")
            except (OSError, RuntimeError) as e:
                logger.warning(f"Failed to create StatefulTerminal: {e}. Commands will use subprocess fallback.")

        ctx = ExecutionContext(
            workspace_paths=self.config.workspace_paths,
            cwd=self._terminal.get_cwd() if self._terminal else (self.config.workdir or (self.config.workspace_paths[0] if self.config.workspace_paths else os.getcwd())),
            allowed_paths=self.config.allowed_paths,
            memory_manager=self.memory_manager,
            config=self.config,
            tool_registry=self.tool_registry,
            shared_terminal=self._terminal,
        )
        # Pass LLM client and model for tools that need LLM access
        ctx.metadata["llm_client"] = self.llm_client
        ctx.metadata["model"] = self.config.model
        ctx.metadata["server_port"] = int(os.environ.get("PORT", 8000))
        ctx.metadata["executor"] = self
        return ctx

    def _inject_marathon_token_budget_if_needed(self, messages: list[ChatMessage]) -> None:
        """Append marathon token_target instructions + stats to the system message."""
        append_marathon_budget_to_messages(
            messages,
            target_total_tokens=self.config.prompt.token_target,
            used_prompt_tokens=self._total_prompt_tokens,
            used_completion_tokens=self._total_completion_tokens,
            last_prompt_tokens=self._last_prompt_tokens,
            last_completion_tokens=self._last_completion_tokens,
        )

    def _run_stop_hook_block(self, tool_name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        from cortex.extensions.hooks import (
            build_hook_argv,
            format_hook_block_message,
            resolve_stop_hook_path,
            run_stop_hook,
        )

        cmd = (self.config.stop_hook_cmd or "").strip()
        script = resolve_stop_hook_path(
            self.config.workspace_paths,
            cwd=self._execution_context.cwd,
        )
        argv = build_hook_argv(cmd if cmd else None, script)
        if not argv:
            return True, ""
        ws = self._execution_context.cwd or (
            self.config.workspace_paths[0] if self.config.workspace_paths else os.getcwd()
        )
        code, _out, err = run_stop_hook(argv, tool_name, arguments, workspace=ws)
        if code == 0:
            return True, ""
        logger.debug(
            "Stop hook blocked tool=%s exit=%s stderr=%s",
            tool_name,
            code,
            (err or "")[:400],
        )
        return False, format_hook_block_message(err)

    def _apply_token_budget_to_finish_result(
        self, tool_name: str, result: StepResult
    ) -> tuple[StepResult, str | None]:
        from cortex.llm.budget import finish_blocked_user_nudge

        if tool_name != "finish" or not result.success or not result.metadata.get("is_finish"):
            return result, None
        target = self.config.prompt.token_target
        if target <= 0:
            return result, None
        used = self._total_prompt_tokens + self._total_completion_tokens
        floor = max(0, int(target * self.config.prompt.token_target_floor_ratio))
        if used >= floor:
            return result, None
        nudge = finish_blocked_user_nudge(used, target)
        return StepResult(
            output=nudge,
            success=True,
            step_type=result.step_type,
            metadata={},
        ), nudge

    def _build_conversation_text(self) -> str:
        return checkpoint.build_conversation_text(self)

    def _save_checkpoint(self) -> None:
        checkpoint.save_checkpoint(self)

    def get_execution_stats(self) -> dict:
        """Get execution statistics."""
        stats = {
            "status": self._status.value,
            "total_prompt_tokens": self._total_prompt_tokens,
            "total_completion_tokens": self._total_completion_tokens,
        }
        if self._trajectory:
            stats["trajectory"] = {
                "id": self._trajectory.id,
                "steps": len(self._trajectory),
                "termination_reason": self._trajectory.termination_reason.value,
                "stats": self._trajectory.stats.to_dict(),
            }
        return stats


# Re-export for backward compatibility
_friendly_error_message = friendly_error_message
__all__ = [
    "CascadeExecutor",
    "_friendly_error_message",
    "friendly_error_message",
    "register_default_tools",
    "register_mcp_tools",
    "register_mcp_tools_from_config",
]
