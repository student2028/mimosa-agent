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


from cortex.config import (
    CascadeConfig,
    CascadeRunStatus,
    HookAction,
)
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
from cortex.trajectory import (
    CortexTrajectory,
    CortexTrajectoryStep,
    TerminationReason,
    TrajectoryType,
)

logger = logging.getLogger(__name__)

_GOAL_CONTRACT_KEY = "goal_contract"
_SUBMISSION_WORKFLOW_TERMS = (
    "alpha",
    "backtest",
    "simulation",
    "quality",
    "fitness",
    "sharpe",
    "submit if good",
    "if good",
    "回测",
    "质量",
    "达标",
    "如果好",
    "若好",
)
_NEGATED_SUBMISSION_PHRASES = (
    "don't submit",
    "do not submit",
    "no submission",
    "不要提交",
    "先不要提交",
    "暂不提交",
    "不用提交",
    "无需提交",
)
_EXPLICIT_SUBMISSION_CONTRACT_PATTERNS = (
    re.compile(r"\bkeep going until\b.*\bsubmitted successfully\b"),
    re.compile(r"\buntil at least one alpha is submitted successfully\b"),
    re.compile(r"\b(at least one alpha|successful submission)\b.*\b(before stopping|before you stop|cannot stop|can't stop)\b"),
)
_EXPLICIT_SUBMISSION_CONTRACT_PHRASES_COMPACT = (
    "至少成功提交一个alpha",
    "至少成功提交一个因子",
    "至少成功提交一个策略",
    "没提交成功之前不能结束",
    "没有提交成功之前不能结束",
    "没提交成功不能结束",
    "没有提交成功不能结束",
    "提交成功之前不能结束",
    "提交成功才算完成",
    "成功提交之后才能结束",
    "成功提交一个才能结束",
)
_SUBMISSION_TOOL_BLOCKLIST = (
    "check",
    "quality",
    "status",
    "validate",
    "validation",
    "preview",
    "eligibility",
)


def _schedule_core_memory_extraction(
    *,
    messages: list[ChatMessage],
    memory_manager: MemoryManager | None,
    config: CascadeConfig,
    get_utility_llm: Callable[[], LLMClient],
) -> None:
    """
    Fire-and-forget passive Core Memory extraction at end of a cascade turn.

    Uses ``asyncio.create_task`` when a loop is running; otherwise a daemon thread
    with ``asyncio.run`` so sync ``execute()`` still schedules extraction.
    """
    if not messages or not memory_manager or not memory_manager.core_memory:
        return
    if not config.memory_enabled:
        return
    if not config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES"):
        return

    async def _run() -> None:
        try:
            await extract_session_memories(
                messages,
                memory_manager,
                llm_client=get_utility_llm(),
                model=config.effective_utility_model,
            )
        except Exception as e:
            logger.warning("Core memory session extraction failed (non-fatal): %s", e)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None:
        loop.create_task(_run())
    else:
        threading.Thread(
            target=lambda: asyncio.run(_run()),
            name="cortex-core-memory-extract",
            daemon=True,
        ).start()


def _append_bridge_context_to_messages(messages: list[ChatMessage]) -> None:
    from cortex.prompt.context_bridge import build_bridge_context

    block = build_bridge_context()
    if not block:
        return
    for msg in messages:
        if msg.role != Role.SYSTEM:
            continue
        content = msg.content
        if isinstance(content, str):
            msg.content = f"{content}\n\n{block}"
        elif isinstance(content, list):
            for part in reversed(content):
                if isinstance(part, dict) and part.get("type") == "text":
                    part["text"] = (part.get("text") or "") + "\n\n" + block
                    break
            else:
                content.append({"type": "text", "text": block})
        else:
            msg.content = block if content is None else f"{content}\n\n{block}"
        return


def _append_skills_to_system_prompt(
    system_prompt: str | list,
    skills_section: str,
) -> str | list:
    """Append the skills index to the system prompt, preserving cache boundaries."""
    if not skills_section:
        return system_prompt
    if isinstance(system_prompt, str):
        return system_prompt + "\n\n" + skills_section
    blocks = list(system_prompt)
    if len(blocks) == 1 and isinstance(blocks[0], dict) and blocks[0].get(
        "cache_control"
    ):
        blocks.append({"type": "text", "text": skills_section})
        return blocks
    last = blocks[-1]
    if isinstance(last, dict) and last.get("type") == "text":
        blocks[-1] = {
            **last,
            "text": (last.get("text") or "") + "\n\n" + skills_section,
        }
    else:
        blocks.append({"type": "text", "text": skills_section})
    return blocks


def _friendly_error_message(exc: Exception) -> str:
    """Translate common LLM / network errors into user-friendly messages."""
    msg = str(exc)
    # Non-VLM model receiving image input
    if "not a VLM" in msg or "Vision Language Model" in msg:
        return (
            "⚠️ 当前模型不支持图片输入\n\n"
            "该模型是纯文本模型，无法处理图片。"
            "请切换到支持视觉的模型（如 GLM-4V、Qwen-VL 等），或仅发送文字消息。"
        )
    # Connection errors
    if "ConnectError" in msg or "Connection error" in msg or "All connection attempts failed" in msg:
        return (
            "⚠️ 无法连接到 AI 服务\n\n"
            "请检查：1) 网络连接是否正常  2) 代理软件是否开启  3) API 地址是否正确"
        )
    # Rate limiting
    if "rate limit" in msg.lower() or "429" in msg:
        return "⚠️ 请求频率过高，请稍后再试。"
    # Auth errors
    if "401" in msg or "Unauthorized" in msg or "Invalid API Key" in msg.lower():
        return "⚠️ API Key 无效或已过期，请在设置中检查配置。"
    # Context length exceeded
    if "context length" in msg.lower() or "maximum context" in msg.lower() or "too long" in msg.lower():
        return (
            "⚠️ 对话内容超出模型上下文长度限制\n\n"
            "请尝试开启新对话，或切换到支持更大上下文的模型。"
        )
    # Quota / billing
    if "quota" in msg.lower() or "insufficient" in msg.lower() or "402" in msg:
        # Extract a useful hint from the raw error when possible
        if "free-models-per-day" in msg or "rate limit" in msg.lower():
            return "⚠️ 免费模型每日请求次数已达上限，请等待重置(UTC 0点)或切换到其他模型。"
        if "spend limit" in msg.lower():
            return "⚠️ API Key 消费限额已达上限，请到 OpenRouter 调整限额或充值。"
        return "⚠️ API 额度不足，请检查账户余额。"
    # Generic fallback — still show the original error for debugging
    return f"❌ 请求失败：{msg}"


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
        self._llm_invocation_seq: int = 0  # prompt snapshot + debugging (per executor run)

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

    def _initialize_goal_contract(self, user_input: str) -> None:
        contract = self._build_goal_contract(user_input)
        if contract:
            self._execution_context.metadata[_GOAL_CONTRACT_KEY] = contract
        else:
            self._execution_context.metadata.pop(_GOAL_CONTRACT_KEY, None)

    def _build_goal_contract(self, user_input: str) -> dict[str, Any]:
        text = (user_input or "").lower()
        is_submission_workflow = any(term in text for term in _SUBMISSION_WORKFLOW_TERMS)
        if not is_submission_workflow:
            return {}

        compact_text = re.sub(r"\s+", "", text)
        if any(phrase in text for phrase in _NEGATED_SUBMISSION_PHRASES):
            return {}
        if any(phrase in compact_text for phrase in _NEGATED_SUBMISSION_PHRASES):
            return {}

        has_explicit_contract = any(
            pattern.search(text) for pattern in _EXPLICIT_SUBMISSION_CONTRACT_PATTERNS
        ) or any(
            phrase in compact_text for phrase in _EXPLICIT_SUBMISSION_CONTRACT_PHRASES_COMPACT
        )
        if not has_explicit_contract:
            return {}
        return {
            "type": "successful_submission",
            "requires_successful_submission": True,
            "successful_submission_observed": False,
            "submission_attempts": 0,
        }

    def _goal_contract(self) -> dict[str, Any]:
        contract = self._execution_context.metadata.get(_GOAL_CONTRACT_KEY)
        if isinstance(contract, dict):
            return contract
        return {}

    def _requires_successful_submission(self) -> bool:
        contract = self._goal_contract()
        return bool(contract.get("requires_successful_submission"))

    def _has_successful_submission(self) -> bool:
        contract = self._goal_contract()
        return bool(contract.get("successful_submission_observed"))

    def _is_submission_tool_name(self, tool_name: str) -> bool:
        name = (tool_name or "").lower()
        if "submit" not in name:
            return False
        return not any(term in name for term in _SUBMISSION_TOOL_BLOCKLIST)

    def _record_goal_contract_tool_outcome(self, tool_name: str, result: StepResult) -> None:
        if not self._requires_successful_submission():
            return
        if not self._is_submission_tool_name(tool_name):
            return
        contract = self._goal_contract()
        contract["submission_attempts"] = int(contract.get("submission_attempts", 0)) + 1
        if result.success or result.metadata.get("submission_succeeded"):
            contract["successful_submission_observed"] = True

    def _submission_required_nudge(self) -> str:
        attempts = int(self._goal_contract().get("submission_attempts", 0))
        attempt_suffix = f" Submission attempts observed so far: {attempts}." if attempts else ""
        return (
            "NUDGE: This task is not complete yet. The user explicitly asked for a successful "
            "submission before stopping, and no successful submission has been observed."
            f"{attempt_suffix} Continue using tools until a submission succeeds. "
            "If you are blocked by missing permissions or need the user to decide something, "
            "use ask_user_question instead of stopping."
        )

    def _should_nudge_for_unmet_submission_goal(self) -> bool:
        return self._requires_successful_submission() and not self._has_successful_submission()

    def _apply_goal_contract_to_finish_result(
        self,
        tool_name: str,
        result: StepResult,
    ) -> tuple[StepResult, str | None]:
        if tool_name != "finish" or not result.success or not result.metadata.get("is_finish"):
            return result, None
        if not self._should_nudge_for_unmet_submission_goal():
            return result, None
        nudge = self._submission_required_nudge()
        return StepResult(
            output=nudge,
            success=True,
            step_type=result.step_type,
            metadata={},
        ), nudge

    def _max_invocations_message(self, default_message: str) -> str:
        if self._trajectory and self._trajectory.termination_reason == TerminationReason.MAX_INVOCATIONS:
            if self._should_nudge_for_unmet_submission_goal():
                return "Max invocations reached before achieving the required successful submission."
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
        self._initialize_goal_contract(user_input)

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

        from cortex.tools.computer_lock import acquire_lock, release_lock
        session_id = self._execution_context.metadata.get("root_conversation_id") or self._trajectory.id
        has_computer_lock = acquire_lock(session_id)

        try:
            result = self._run_loop(user_input, active_files)
        except Exception as e:
            self._trajectory.termination_reason = TerminationReason.ERROR
            logger.error(f"Cascade failed: {e}", exc_info=True)
            result = _friendly_error_message(e)
        finally:
            if has_computer_lock and session_id == self._trajectory.id:
                release_lock(session_id)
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
                    _schedule_core_memory_extraction(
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
        self._initialize_goal_contract(user_input)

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

        from cortex.tools.computer_lock import acquire_lock, release_lock
        session_id = self._execution_context.metadata.get("root_conversation_id") or self._trajectory.id
        has_computer_lock = acquire_lock(session_id)

        try:
            result = await self._run_loop_async(user_input, active_files)
        except Exception as e:
            self._trajectory.termination_reason = TerminationReason.ERROR
            logger.error(f"Cascade failed: {e}", exc_info=True)
            result = _friendly_error_message(e)
        finally:
            if has_computer_lock and session_id == self._trajectory.id:
                release_lock(session_id)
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
                    _schedule_core_memory_extraction(
                        messages=history_messages,
                        memory_manager=memory_manager,
                        config=config,
                        get_utility_llm=self._get_utility_llm_client,
                    )

        except Exception as e:
            logger.warning("Post-turn cleanup failed (non-fatal): %s", e)

    def _run_loop(self, user_input: str, active_files: list[str] | None) -> str:
        """
        The core Agent loop.

        Implements the core component loop in CascadeExecutor.
        """
        invocation_count = 0
        last_text_response = ""
        _consecutive_error_sig: str | None = None
        _consecutive_error_count: int = 0
        _CIRCUIT_BREAKER_THRESHOLD = 3
        _consecutive_length_truncations = 0
        _consecutive_finish_nudges = 0

        while invocation_count < self.config.max_invocations:
            # Check cancellation
            if self._canceled:
                if self._cancel_superseded:
                    self._trajectory.termination_reason = TerminationReason.SUPERSEDED
                    return last_text_response or "Interrupted by a new message."
                self._trajectory.termination_reason = TerminationReason.USER_CANCELED
                return last_text_response or "Canceled by user."

            invocation_count += 1
            logger.debug(f"Invocation {invocation_count}/{self.config.max_invocations}")

            # ── Step 1: Build prompt messages ──
            messages = self._build_prompt(user_input, active_files)

            # ── Step 2: Get tool schemas ──
            tools = self.tool_registry.get_openai_tools(
                exclude=self.config.disabled_tools,
                include=self.config.allowed_tools,
            )

            # ── Step 3: Call LLM ──
            try:
                completion = self._call_llm(messages, tools)
            except asyncio.CancelledError:
                if self._canceled:
                    if self._cancel_superseded:
                        self._trajectory.termination_reason = TerminationReason.SUPERSEDED
                        return last_text_response or "Interrupted by a new message."
                    self._trajectory.termination_reason = TerminationReason.USER_CANCELED
                    return last_text_response or "Canceled by user."
                raise

            # Track token usage (BEFORE callback so total_* is up-to-date)
            self._total_prompt_tokens += completion.usage.prompt_tokens
            self._total_completion_tokens += completion.usage.completion_tokens
                
            if self._on_llm_response:
                self._on_llm_response(completion)
            self._last_prompt_tokens = completion.usage.prompt_tokens
            self._last_completion_tokens = completion.usage.completion_tokens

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
                        self._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
                        break
                    
                    logger.warning(
                        "LLM output truncated (finish_reason=length) at invocation %d, "
                        "continuing loop to let the model resume.",
                        invocation_count,
                    )
                    text_step = self._trajectory.create_step(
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
                    empty_retries = getattr(self, '_empty_retries', 0)
                    if empty_retries < 2:
                        self._empty_retries = empty_retries + 1
                        logger.warning(
                            "Empty response from model (retry %d/2), retrying...",
                            empty_retries + 1,
                        )
                        continue
                    self._empty_retries = 0
                else:
                    self._empty_retries = 0

                if self._should_nudge_for_unmet_submission_goal():
                    logger.warning(
                        "Agent returned NO_TOOL_CALL before a required successful submission. Nudging."
                    )
                    nudge_msg = self._submission_required_nudge()
                    text_step = self._trajectory.create_step(
                        step_type=StepType.USER_INPUT,
                        source=StepSource.SYSTEM,
                    )
                    text_step.output = nudge_msg
                    text_step.mark_done(nudge_msg)
                    continue

                todo_list = self._execution_context.metadata.get("todo_list")
                if isinstance(todo_list, list):
                    has_pending = any(t.get("status") in ("pending", "in_progress") for t in todo_list)
                    if has_pending:
                        _todo_nudge_retries = getattr(self, '_todo_nudge_retries', 0)
                        if _todo_nudge_retries < 3:
                            self._todo_nudge_retries = _todo_nudge_retries + 1
                            logger.warning("Agent returned NO_TOOL_CALL but has pending todos. Nudging (retry %d/3).", self._todo_nudge_retries)
                            nudge_msg = "NUDGE: There are still pending or in_progress tasks in your todo list. Please invoke the appropriate tool to execute the next task. Do not stop."
                            text_step = self._trajectory.create_step(
                                step_type=StepType.USER_INPUT,
                                source=StepSource.SYSTEM,
                            )
                            text_step.output = nudge_msg
                            text_step.mark_done(nudge_msg)
                            continue
                        else:
                            logger.warning("Agent returned NO_TOOL_CALL with pending todos, but max nudge retries reached.")

                self._trajectory.termination_reason = TerminationReason.NO_TOOL_CALL

                # Record the assistant message as a step
                text_step = self._trajectory.create_step(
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
                step = self._trajectory.create_step(
                    step_type=self._resolve_step_type(tool_name),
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
                from cortex.hooks import detect_danger
                danger = detect_danger(t_name, t_args)
                if danger:
                    logger.warning("DANGER DETECTED: %s — %s", t_name, danger)
                    return idx, StepResult.error_result(
                        f"⛔ BLOCKED: {danger}. This command is too dangerous to auto-execute. "
                        f"If the user explicitly requested this, use ask_user_question to confirm first."
                    ), None

                if not self.config.fire_hook(HookAction.PRE_RUN_COMMAND, {
                    "tool_name": t_name, "arguments": t_args,
                }):
                    return idx, StepResult.error_result("Blocked by hook"), None

                allowed, hook_err = self._run_stop_hook_block(t_name, t_args)
                if not allowed:
                    return idx, StepResult(
                        output=hook_err,
                        success=False,
                        error=hook_err,
                    ), None

                step.mark_running()
                if self._on_step_start:
                    self._on_step_start(step)

                logger.info(
                    "Executing tool (%s): %s args=%s",
                    "async" if hasattr(self, "_on_llm_chunk") else "sync", # roughly
                    t_name,
                    json.dumps(t_args, ensure_ascii=False)[:200],
                )
                result = self._execute_tool(t_name, t_args)
                self._record_goal_contract_tool_outcome(t_name, result)
                result, nudge = self._apply_goal_contract_to_finish_result(t_name, result)
                if nudge is None:
                    result, nudge = self._apply_token_budget_to_finish_result(t_name, result)
                return idx, result, nudge

            # --- Intelligent Concurrency ---
            # Pure info-gathering tools are safe to execute concurrently to save time.
            # Any tool interacting with GUI or filesystem is executed sequentially to preserve causality.
            _CONCURRENT_SAFE = {"search_web", "read_url_content", "view_file", "list_dir", "grep_search", "browser_snapshot", "run_command"}
            use_concurrent = len(tool_calls) > 1 and all(tc.function.name in _CONCURRENT_SAFE for tc in tool_calls)

            raw_results: list[tuple[int, StepResult, str | None]] = []

            if use_concurrent:
                logger.info("Executing %d read-only tools concurrently", len(tool_calls))
                max_workers = min(len(tool_calls), 8)
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futures = {pool.submit(_exec_one, i): i for i in range(len(tool_calls))}
                    for future in as_completed(futures):
                        if self._canceled:
                            for f in futures: f.cancel()
                            break
                        raw_results.append(future.result())
            else:
                logger.info("Executing %d tools sequentially to preserve causality", len(tool_calls))
                for i in range(len(tool_calls)):
                    if self._canceled:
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

                if self._on_step_complete:
                    self._on_step_complete(step)

                self.config.fire_hook(HookAction.POST_RUN_COMMAND, {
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
                    self._trajectory.termination_reason = TerminationReason.FINISH_TOOL
                    return finish_result or finish_nudge
                    
                nu = self._trajectory.create_step(
                    step_type=StepType.USER_INPUT,
                    source=StepSource.SYSTEM,
                )
                nu.output = finish_nudge
                nu.mark_done(finish_nudge)
            else:
                _consecutive_finish_nudges = 0

            if finish_result is not None:
                self._trajectory.termination_reason = TerminationReason.FINISH_TOOL
                return finish_result

            # ── Step 6: Checkpoint ──
            if self.config.checkpoint_enabled and self.config.checkpoint_dir:
                self._save_checkpoint()

        else:
            # Max invocations reached
            self._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
            logger.warning(f"Max invocations ({self.config.max_invocations}) reached")

        if not last_text_response:
            if self._trajectory.termination_reason == TerminationReason.NO_TOOL_CALL:
                return "[Error] Model stopped generating and returned an empty response without tool calls."
            return self._max_invocations_message("Max invocations reached.")
        if self._trajectory.termination_reason == TerminationReason.MAX_INVOCATIONS:
            return self._max_invocations_message(last_text_response)
        return last_text_response

    async def _run_loop_async(
        self, user_input: str, active_files: list[str] | None
    ) -> str:
        """Async variant of the core Agent loop."""
        invocation_count = 0
        last_text_response = ""
        _consecutive_error_sig: str | None = None
        _consecutive_error_count: int = 0
        _CIRCUIT_BREAKER_THRESHOLD = 3
        _consecutive_length_truncations = 0
        _consecutive_finish_nudges = 0

        while invocation_count < self.config.max_invocations:
            if self._canceled:
                if self._cancel_superseded:
                    self._trajectory.termination_reason = TerminationReason.SUPERSEDED
                    return last_text_response or "Interrupted by a new message."
                self._trajectory.termination_reason = TerminationReason.USER_CANCELED
                return last_text_response or "Canceled by user."

            invocation_count += 1
            logger.debug(f"Invocation {invocation_count}/{self.config.max_invocations}")

            messages = await self._build_prompt_async(user_input, active_files)
            tools = self.tool_registry.get_openai_tools(
                exclude=self.config.disabled_tools,
                include=self.config.allowed_tools,
            )

            try:
                completion = await self._call_llm_async(messages, tools)
            except asyncio.CancelledError:
                if self._canceled:
                    if self._cancel_superseded:
                        self._trajectory.termination_reason = TerminationReason.SUPERSEDED
                        return last_text_response or "Interrupted by a new message."
                    self._trajectory.termination_reason = TerminationReason.USER_CANCELED
                    return last_text_response or "Canceled by user."
                raise

            # Track token usage (BEFORE callback so total_* is up-to-date)
            self._total_prompt_tokens += completion.usage.prompt_tokens
            self._total_completion_tokens += completion.usage.completion_tokens

            if self._on_llm_response:
                self._on_llm_response(completion)
            self._last_prompt_tokens = completion.usage.prompt_tokens
            self._last_completion_tokens = completion.usage.completion_tokens
            assistant_msg = completion.message

            if not assistant_msg.has_tool_calls():
                last_text_response = assistant_msg.content or ""

                # Handle output truncation (finish_reason='length'):
                # Record partial text and continue loop so LLM can resume.
                if completion.finish_reason == "length":
                    _consecutive_length_truncations += 1
                    if _consecutive_length_truncations >= 15:
                        logger.error("Maximum consecutive length truncations reached (15). Aborting loop.")
                        last_text_response = "[Error] Maximum consecutive length truncations reached. Aborting to prevent infinite loop."
                        self._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
                        break
                    
                    logger.warning(
                        "LLM output truncated (finish_reason=length) at invocation %d, "
                        "continuing loop to let the model resume.",
                        invocation_count,
                    )
                    text_step = self._trajectory.create_step(
                        step_type=StepType.INFORM,
                        source=StepSource.MODEL,
                    )
                    text_step.assistant_message = assistant_msg
                    text_step.mark_done(last_text_response)
                    continue  # ← continue, NOT break
                else:
                    _consecutive_length_truncations = 0

                # If the response is empty, retry a few times before giving up
                if not last_text_response:
                    empty_retries = getattr(self, '_empty_retries', 0)
                    if empty_retries < 2:
                        self._empty_retries = empty_retries + 1
                        logger.warning(
                            "Empty response from model (retry %d/2), retrying...",
                            empty_retries + 1,
                        )
                        continue
                    self._empty_retries = 0
                else:
                    self._empty_retries = 0

                if self._should_nudge_for_unmet_submission_goal():
                    logger.warning(
                        "Agent returned NO_TOOL_CALL before a required successful submission. Nudging."
                    )
                    nudge_msg = self._submission_required_nudge()
                    text_step = self._trajectory.create_step(
                        step_type=StepType.USER_INPUT,
                        source=StepSource.SYSTEM,
                    )
                    text_step.output = nudge_msg
                    text_step.mark_done(nudge_msg)
                    continue

                todo_list = self._execution_context.metadata.get("todo_list")
                if isinstance(todo_list, list):
                    has_pending = any(t.get("status") in ("pending", "in_progress") for t in todo_list)
                    if has_pending:
                        _todo_nudge_retries = getattr(self, '_todo_nudge_retries', 0)
                        if _todo_nudge_retries < 3:
                            self._todo_nudge_retries = _todo_nudge_retries + 1
                            logger.warning("Agent returned NO_TOOL_CALL but has pending todos. Nudging (retry %d/3).", self._todo_nudge_retries)
                            nudge_msg = "NUDGE: There are still pending or in_progress tasks in your todo list. Please invoke the appropriate tool to execute the next task. Do not stop."
                            text_step = self._trajectory.create_step(
                                step_type=StepType.USER_INPUT,
                                source=StepSource.SYSTEM,
                            )
                            text_step.output = nudge_msg
                            text_step.mark_done(nudge_msg)
                            continue
                        else:
                            logger.warning("Agent returned NO_TOOL_CALL with pending todos, but max nudge retries reached.")

                self._trajectory.termination_reason = TerminationReason.NO_TOOL_CALL
                text_step = self._trajectory.create_step(
                    step_type=StepType.INFORM,
                    source=StepSource.MODEL,
                )
                text_step.assistant_message = assistant_msg
                text_step.mark_done(last_text_response)
                break

            _consecutive_length_truncations = 0
            tool_calls = assistant_msg.tool_calls
            steps: list[CortexTrajectoryStep] = []
            finish_result: str | None = None
            finish_nudge: str | None = None

            for tool_call in tool_calls:
                tool_name = tool_call.function.name
                arguments = tool_call.function.parsed_arguments()
                step = self._trajectory.create_step(
                    step_type=self._resolve_step_type(tool_name),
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

                # Built-in danger detection
                from cortex.hooks import detect_danger
                danger = detect_danger(t_name, t_args)
                if danger:
                    logger.warning("DANGER DETECTED: %s — %s", t_name, danger)
                    return idx, StepResult.error_result(
                        f"⛔ BLOCKED: {danger}. This command is too dangerous to auto-execute. "
                        f"If the user explicitly requested this, use ask_user_question to confirm first."
                    ), None

                if not self.config.fire_hook(
                    HookAction.PRE_RUN_COMMAND,
                    {"tool_name": t_name, "arguments": t_args},
                ):
                    return idx, StepResult.error_result("Blocked by hook"), None

                allowed, hook_err = await asyncio.to_thread(
                    self._run_stop_hook_block, t_name, t_args
                )
                if not allowed:
                    return idx, StepResult(
                        output=hook_err,
                        success=False,
                        error=hook_err,
                    ), None

                step.mark_running()
                if self._on_step_start:
                    self._on_step_start(step)

                logger.info(
                    "Executing tool (async): %s args=%s",
                    t_name,
                    json.dumps(t_args, ensure_ascii=False)[:200],
                )
                result = await self._execute_tool_async(t_name, t_args)
                self._record_goal_contract_tool_outcome(t_name, result)
                result, nudge = self._apply_goal_contract_to_finish_result(t_name, result)
                if nudge is None:
                    result, nudge = self._apply_token_budget_to_finish_result(t_name, result)
                return idx, result, nudge

            # --- Intelligent Concurrency ---
            _CONCURRENT_SAFE = {"search_web", "read_url_content", "view_file", "list_dir", "grep_search", "browser_snapshot", "run_command"}
            use_concurrent = len(tool_calls) > 1 and all(tc.function.name in _CONCURRENT_SAFE for tc in tool_calls)

            raw_results: list = []

            if use_concurrent:
                logger.info("Executing %d read-only tools concurrently (async)", len(tool_calls))
                tasks = [asyncio.create_task(_exec_one(i)) for i in range(len(tool_calls))]
                for t in tasks:
                    self._current_tasks.add(t)
                try:
                    gathered = await asyncio.gather(*tasks, return_exceptions=True)
                    for item in gathered:
                        if isinstance(item, BaseException):
                            if isinstance(item, (asyncio.CancelledError, KeyboardInterrupt)) and self._canceled:
                                break
                            raise item
                        raw_results.append(item)
                finally:
                    for t in tasks:
                        self._current_tasks.discard(t)
            else:
                logger.info("Executing %d tools sequentially to preserve causality (async)", len(tool_calls))
                for i in range(len(tool_calls)):
                    if self._canceled:
                        break
                    try:
                        raw_results.append(await _exec_one(i))
                    except (asyncio.CancelledError, KeyboardInterrupt):
                        if self._canceled:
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
                    err_sig = f"{t_name}::{(result.error or result.output)[:120]}"
                    if err_sig == _consecutive_error_sig:
                        _consecutive_error_count += 1
                    else:
                        _consecutive_error_sig = err_sig
                        _consecutive_error_count = 1
                if result.metadata:
                    step.metadata.update(result.metadata)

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

                if self._on_step_complete:
                    self._on_step_complete(step)

                self.config.fire_hook(
                    HookAction.POST_RUN_COMMAND,
                    {
                        "tool_name": t_name,
                        "result": result.output,
                        "success": result.success,
                    },
                )

                if result.metadata.get("is_finish"):
                    finish_result = result.output
                elif result.metadata.get("awaiting_answer"):
                    finish_result = result.output

            if finish_nudge:
                _consecutive_finish_nudges += 1
                if _consecutive_finish_nudges >= 15:
                    logger.error("Too many finish blocked users nudges (15). Allowing finish to pass.")
                    self._trajectory.termination_reason = TerminationReason.FINISH_TOOL
                    return finish_result or finish_nudge
                    
                nu = self._trajectory.create_step(
                    step_type=StepType.USER_INPUT,
                    source=StepSource.SYSTEM,
                )
                nu.output = finish_nudge
                nu.mark_done(finish_nudge)
            else:
                _consecutive_finish_nudges = 0

            if finish_result is not None:
                self._trajectory.termination_reason = TerminationReason.FINISH_TOOL
                return finish_result

            if self.config.checkpoint_enabled and self.config.checkpoint_dir:
                self._save_checkpoint()
            await asyncio.sleep(0)

        else:
            self._trajectory.termination_reason = TerminationReason.MAX_INVOCATIONS
            logger.warning(f"Max invocations ({self.config.max_invocations}) reached")

        if not last_text_response:
            if self._trajectory.termination_reason == TerminationReason.NO_TOOL_CALL:
                return "[Error] Model stopped generating and returned an empty response without calling any tools."
            return self._max_invocations_message("Max invocations reached.")
        if self._trajectory.termination_reason == TerminationReason.MAX_INVOCATIONS:
            return self._max_invocations_message(last_text_response)
        return last_text_response

    def _resolve_skills(self) -> list:
        from cortex.skills import discover_skills
        all_discovered = []
        from cortex.env import get_real_home
        user_skills_dir = get_real_home() / ".agents" / "skills"
        all_discovered.extend(discover_skills(user_skills_dir))
        # Project-local skills (CWD/skills/)
        cwd_skills = Path.cwd() / "skills"
        if cwd_skills.exists():
            all_discovered.extend(discover_skills(cwd_skills))
        if self.config.checkpoint_dir:
            project_skills_dir = Path(self.config.checkpoint_dir).parent / "skills"
            if project_skills_dir != cwd_skills:
                all_discovered.extend(discover_skills(project_skills_dir))
            
        if not self.config.skills_paths:
            return all_discovered
            
        # Filter discovered skills by name or path
        allowed = set(self.config.skills_paths)
        final_skills = [
            s for s in all_discovered 
            if s.name in allowed or s.path in allowed
        ]
        
        # Handle explicit custom directory paths that weren't globally discovered
        known_names = {s.name for s in all_discovered}
        known_paths = {s.path for s in all_discovered}
        for sp in allowed:
            if sp not in known_names and sp not in known_paths:
                resolved = Path(sp).expanduser()
                if resolved.is_dir():
                    final_skills.extend(discover_skills(resolved))
                
        return final_skills

    def _uses_final_system_prompt_override(self) -> bool:
        return (
            self.config.prompt.system_prompt_override is not None
            and self.config.prompt.system_prompt_override_is_final
        )

    def _build_prompt(
        self, user_input: str, active_files: list[str] | None
    ) -> list[ChatMessage]:
        """
        Build the complete prompt for the LLM.

        Uses the Section system with mode-specific prompt profiles:
        1. System prompt (mode-specific: Ask/Plan/Code)
        2. Memory section (SYSTEM-RETRIEVED-MEMORY)
        3. Conversation history (from trajectory)
        4. User input (if first turn)
        """
        messages: list[ChatMessage] = []
        isolated_system_prompt = self._uses_final_system_prompt_override()

        # Section 1: System prompt — mode-aware
        system_prompt = self.config.get_effective_system_prompt(
            mode_prompt=self._mode_profile.system_prompt or None
        )
        if not isolated_system_prompt:
            # Section 2b: Inject skills index (progressive disclosure)
            # Only name + description injected; agent reads full content via view_file
            from cortex.skills import build_skills_prompt_section

            skills_section = build_skills_prompt_section(self._resolve_skills())
            system_prompt = _append_skills_to_system_prompt(system_prompt, skills_section)

        messages.append(ChatMessage.system(system_prompt))

        # Section 3: Inject memories
        if not isolated_system_prompt and self.memory_manager and self.config.memory_enabled:
            messages = self.memory_manager.inject_into_prompt(
                messages,
                active_files=active_files,
                conversation_id=self._trajectory.id if self._trajectory else None,
                active_limit=self.config.active_memory_limit,
                retrieval_query=user_input,
                retrieved_limit=min(3, self.config.search_memory_limit),
            )

        # Section 4: Conversation history from trajectory
        if self._trajectory:
            history = self._trajectory.build_message_history()
            messages.extend(history)

        messages = compact_tool_results_for_llm(messages)
        if not isolated_system_prompt:
            self._inject_marathon_token_budget_if_needed(messages)
            _append_bridge_context_to_messages(messages)

        # ── Token budget management ──
        messages = self._apply_token_budget(messages)

        return messages

    async def _build_prompt_async(
        self, user_input: str, active_files: list[str] | None
    ) -> list[ChatMessage]:
        """Async prompt builder using async token budget compaction."""
        messages: list[ChatMessage] = []
        isolated_system_prompt = self._uses_final_system_prompt_override()

        system_prompt = self.config.get_effective_system_prompt(
            mode_prompt=self._mode_profile.system_prompt or None
        )

        if not isolated_system_prompt:
            from cortex.skills import build_skills_prompt_section

            skills_section = build_skills_prompt_section(self._resolve_skills())
            system_prompt = _append_skills_to_system_prompt(system_prompt, skills_section)

        messages.append(ChatMessage.system(system_prompt))

        if not isolated_system_prompt and self.memory_manager and self.config.memory_enabled:
            messages = self.memory_manager.inject_into_prompt(
                messages,
                active_files=active_files,
                conversation_id=self._trajectory.id if self._trajectory else None,
                active_limit=self.config.active_memory_limit,
                retrieval_query=user_input,
                retrieved_limit=min(3, self.config.search_memory_limit),
            )

        if self._trajectory:
            history = self._trajectory.build_message_history()
            messages.extend(history)

        messages = compact_tool_results_for_llm(messages)
        if not isolated_system_prompt:
            self._inject_marathon_token_budget_if_needed(messages)
            _append_bridge_context_to_messages(messages)

        messages = await self._apply_token_budget_async(messages)
        return messages

    def _apply_token_budget(self, messages: list[ChatMessage]) -> list[ChatMessage]:
        """
        Manage context window using compaction + truncation.

        Dynamically detects context window size from the model registry.
        Triggers compact at `compact_threshold` (default 80%) of the window.
        Falls back to truncation if LLM is unavailable.
        """
        from cortex.context import truncate_messages
        from cortex.llm.models import get_model_context_window

        # Auto-detect from model if not explicitly configured
        max_ctx = self.config.prompt.max_context_tokens
        max_out = self.config.prompt.max_output_tokens
        if max_ctx == 0 or max_out == 0:
            model_ctx, model_out = get_model_context_window(self.config.model)
            if max_ctx == 0:
                max_ctx = model_ctx
            if max_out == 0:
                max_out = model_out

        # Apply compact threshold (e.g., 80% of window)
        threshold = self.config.prompt.compact_threshold
        effective_budget = int(max_ctx * threshold)
        self._maybe_flush_memories_before_compaction(
            messages,
            max_tokens=effective_budget,
            max_output_tokens=max_out,
        )

        truncated, stats = truncate_messages(
            messages,
            max_tokens=effective_budget,
            max_output_tokens=max_out,
            llm_client=self._get_utility_llm_client(),
            model=self.config.effective_utility_model,
        )

        if stats.compacted:
            logger.info(
                f"Context compacted ({self.config.model}, window={max_ctx}, "
                f"threshold={threshold:.0%}): "
                f"{stats.original_tokens}→{stats.final_tokens} tokens"
            )
        elif stats.messages_dropped > 0 or stats.messages_trimmed > 0:
            logger.info(
                f"Context truncated (fallback): "
                f"{stats.original_tokens}→{stats.final_tokens} tokens"
            )

        return truncated

    async def _apply_token_budget_async(
        self, messages: list[ChatMessage]
    ) -> list[ChatMessage]:
        """Async token budget management for the native async executor path."""
        from cortex.context import truncate_messages_async
        from cortex.llm.models import get_model_context_window

        max_ctx = self.config.prompt.max_context_tokens
        max_out = self.config.prompt.max_output_tokens
        if max_ctx == 0 or max_out == 0:
            model_ctx, model_out = get_model_context_window(self.config.model)
            if max_ctx == 0:
                max_ctx = model_ctx
            if max_out == 0:
                max_out = model_out

        threshold = self.config.prompt.compact_threshold
        effective_budget = int(max_ctx * threshold)
        await self._maybe_flush_memories_before_compaction_async(
            messages,
            max_tokens=effective_budget,
            max_output_tokens=max_out,
        )
        truncated, stats = await truncate_messages_async(
            messages,
            max_tokens=effective_budget,
            max_output_tokens=max_out,
            llm_client=self._get_utility_llm_client(),
            model=self.config.effective_utility_model,
        )

        if stats.compacted:
            logger.info(
                f"Context compacted ({self.config.model}, window={max_ctx}, "
                f"threshold={threshold:.0%}): "
                f"{stats.original_tokens}→{stats.final_tokens} tokens"
            )
        elif stats.messages_dropped > 0 or stats.messages_trimmed > 0:
            logger.info(
                f"Context truncated (fallback): "
                f"{stats.original_tokens}→{stats.final_tokens} tokens"
            )

        return truncated

    def _maybe_flush_memories_before_compaction(
        self,
        messages: list[ChatMessage],
        *,
        max_tokens: int,
        max_output_tokens: int,
    ) -> None:
        if not self._should_flush_memories_before_compaction(
            messages, max_tokens, max_output_tokens
        ):
            return

        flush_text = self._build_compaction_flush_text(messages)
        if not flush_text:
            return

        try:
            self.memory_manager.auto_summarize_conversation(
                conversation_text=flush_text,
                llm_client=self._get_utility_llm_client(),
                model=self.config.effective_utility_model,
                conversation_id=self._trajectory.id if self._trajectory else None,
                min_length=self.config.auto_memory_min_conversation_chars,
                max_input_chars=self.config.auto_memory_max_input_chars,
                max_items=self.config.auto_memory_max_items,
            )
        except Exception as e:
            logger.warning("Pre-compaction memory flush failed (non-fatal): %s", e)

    async def _maybe_flush_memories_before_compaction_async(
        self,
        messages: list[ChatMessage],
        *,
        max_tokens: int,
        max_output_tokens: int,
    ) -> None:
        if not self._should_flush_memories_before_compaction(
            messages, max_tokens, max_output_tokens
        ):
            return

        flush_text = self._build_compaction_flush_text(messages)
        if not flush_text:
            return

        try:
            await self.memory_manager.auto_summarize_conversation_async(
                conversation_text=flush_text,
                llm_client=self._get_utility_llm_client(),
                model=self.config.effective_utility_model,
                conversation_id=self._trajectory.id if self._trajectory else None,
                min_length=self.config.auto_memory_min_conversation_chars,
                max_input_chars=self.config.auto_memory_max_input_chars,
                max_items=self.config.auto_memory_max_items,
            )
        except Exception as e:
            logger.warning("Pre-compaction memory flush failed (non-fatal): %s", e)

    def _should_flush_memories_before_compaction(
        self,
        messages: list[ChatMessage],
        max_tokens: int,
        max_output_tokens: int,
    ) -> bool:
        if not self.memory_manager or not self.config.memory_enabled:
            return False
        if not self.config.is_feature_enabled("CASCADE_ENABLE_AUTOMATED_MEMORIES"):
            return False

        from cortex.context import sum_tokens

        budget = max_tokens - max_output_tokens
        if sum_tokens(messages) <= budget:
            return False

        flush_text = self._build_compaction_flush_text(messages)
        if not flush_text:
            return False

        fingerprint = hashlib.sha1(flush_text.encode("utf-8")).hexdigest()
        if fingerprint == self._last_compaction_flush_fingerprint:
            return False

        self._last_compaction_flush_fingerprint = fingerprint
        return True

    def _build_compaction_flush_text(self, messages: list[ChatMessage]) -> str:
        from cortex.context import partition_messages_for_compaction

        _, old_msgs, _ = partition_messages_for_compaction(messages)
        if not old_msgs:
            return ""

        parts: list[str] = []
        for msg in old_msgs:
            role = msg.role.value.capitalize()
            if msg.tool_calls:
                tool_names = ", ".join(tc.function.name for tc in msg.tool_calls)
                parts.append(f"{role} tool calls: {tool_names}")
            if msg.content:
                limit = 500 if msg.tool_call_id else 1200
                if isinstance(msg.content, list):
                    text_parts = [p.get("text", "") for p in msg.content if isinstance(p, dict) and p.get("type") == "text"]
                    raw = " ".join(text_parts)
                    parts.append(f"{role}: {raw[:limit]}")
                else:
                    parts.append(f"{role}: {msg.content[:limit]}")
            if msg.tool_call_id:
                parts.append(f"Tool result for {msg.tool_call_id}")

        return "\n".join(parts)

    def _maybe_write_prompt_snapshot(
        self, messages: list[ChatMessage], tools: list[dict]
    ) -> None:
        """Optional JSON dump of model params + system messages (+ tools); see ``cortex.prompt_snapshot``."""
        from cortex.prompt_snapshot import try_write_prompt_snapshot

        self._llm_invocation_seq += 1
        traj_id = self._trajectory.id if self._trajectory else None
        cs = self._execution_context.metadata.get("cascade_session")
        cascade_id = None
        if cs is not None:
            cascade_id = getattr(cs, "cascade_id", None)
        if not cascade_id:
            cascade_id = self._execution_context.metadata.get("conversation_id")

        max_out = self.config.prompt.max_output_tokens or None
        try_write_prompt_snapshot(
            checkpoint_dir=self.config.checkpoint_dir,
            messages=messages,
            tools=tools if tools else None,
            trajectory_id=traj_id,
            cascade_id=str(cascade_id) if cascade_id else None,
            invocation=self._llm_invocation_seq,
            model=self.config.model,
            temperature=self.config.temperature,
            max_tokens=max_out,
        )

    def _call_llm(
        self, messages: list[ChatMessage], tools: list[dict],
    ) -> CompletionResult:
        """Call the LLM with retry support for 429 rate limits."""
        max_out = self.config.prompt.max_output_tokens or None
        max_retries = 3
        backoff_secs = [15, 30, 60]

        def _intercept_stream_handler(chunk_type: str, chunk_data: Any) -> None:
            if self._canceled:
                raise asyncio.CancelledError("Canceled by user")
            if self._on_llm_chunk:
                self._on_llm_chunk(chunk_type, chunk_data)

        for attempt in range(max_retries + 1):
            if attempt == 0:
                self._maybe_write_prompt_snapshot(messages, tools)
            try:
                return self.llm_client.request_chat_completion(
                    messages=messages,
                    tools=tools if tools else None,
                    model=self.config.model,
                    temperature=self.config.temperature,
                    max_tokens=max_out,
                    stream=True,
                    stream_handler=_intercept_stream_handler,
                )
            except Exception as e:
                err_msg = str(e).lower()
                is_rate_limit = "429" in str(e) or "rate limit" in err_msg or "too many" in err_msg
                if is_rate_limit and attempt < max_retries:
                    wait = backoff_secs[attempt]
                    logger.warning(
                        f"Rate limited (429), retry {attempt + 1}/{max_retries} in {wait}s..."
                    )
                    if self._on_llm_chunk:
                        self._on_llm_chunk(
                            f"\n⏳ 请求频率受限，{wait}秒后自动重试 ({attempt + 1}/{max_retries})...\n",
                            "thought",
                        )
                    # Interruptible sleep: check cancel every 0.5s
                    elapsed = 0.0
                    while elapsed < wait:
                        if self._canceled:
                            raise asyncio.CancelledError("Canceled during rate-limit backoff")
                        time.sleep(min(0.5, wait - elapsed))
                        elapsed += 0.5
                    continue
                raise

    async def _call_llm_async(
        self, messages: list[ChatMessage], tools: list[dict]
    ) -> CompletionResult:
        """Async LLM call with retry support for 429 rate limits."""
        max_out = self.config.prompt.max_output_tokens or None
        max_retries = 3
        backoff_secs = [15, 30, 60]

        def _intercept_stream_handler(chunk_type: str, chunk_data: Any) -> None:
            if self._canceled:
                raise asyncio.CancelledError("Canceled by user")
            if self._on_llm_chunk:
                self._on_llm_chunk(chunk_type, chunk_data)

        for attempt in range(max_retries + 1):
            if attempt == 0:
                self._maybe_write_prompt_snapshot(messages, tools)
            try:
                return await self.llm_client.request_chat_completion_async(
                    messages=messages,
                    tools=tools if tools else None,
                    model=self.config.model,
                    temperature=self.config.temperature,
                    max_tokens=max_out,
                    stream=True,
                    stream_handler=_intercept_stream_handler,
                )
            except Exception as e:
                err_msg = str(e).lower()
                is_rate_limit = "429" in str(e) or "rate limit" in err_msg or "too many" in err_msg
                if is_rate_limit and attempt < max_retries:
                    wait = backoff_secs[attempt]
                    logger.warning(
                        f"Rate limited (429), retry {attempt + 1}/{max_retries} in {wait}s..."
                    )
                    if self._on_llm_chunk:
                        self._on_llm_chunk(
                            f"\n⏳ 请求频率受限，{wait}秒后自动重试 ({attempt + 1}/{max_retries})...\n",
                            "thought",
                        )
                    # Interruptible sleep: check cancel every 0.5s
                    elapsed = 0.0
                    while elapsed < wait:
                        if self._canceled:
                            raise asyncio.CancelledError("Canceled during rate-limit backoff")
                        await asyncio.sleep(min(0.5, wait - elapsed))
                        elapsed += 0.5
                    continue
                raise

    def _execute_tool(self, tool_name: str, arguments: dict[str, Any]) -> StepResult:
        """Execute a single tool call."""
        # Check mode permissions
        if tool_name in self._mode_profile.blocked_tools:
            mode = self._mode_profile.mode_name
            return StepResult.error_result(
                f"Tool '{tool_name}' is not available in {mode} mode. "
                f"Switch to Code mode to use this tool."
            )

        # Enforce allowed_tools whitelist (defense-in-depth against tool hallucination)
        if self.config.allowed_tools and tool_name not in self.config.allowed_tools:
            from cortex.tools.registry import ToolRegistry
            if tool_name not in ToolRegistry.ALWAYS_AVAILABLE:
                logger.warning(
                    "Blocked tool '%s' — not in allowed_tools whitelist", tool_name
                )
                return StepResult.error_result(
                    f"Tool '{tool_name}' is not allowed in this agent profile. "
                    f"Available tools: {sorted(self.config.allowed_tools)}"
                )

        handler = self.tool_registry.get_handler(tool_name)
        if not handler:
            return StepResult.error_result(f"Unknown tool: {tool_name}")

        # ── Normalize parameter names (model may output lowercase) ──
        # Build a case-insensitive map from the tool's schema so e.g.
        # {"query": "..."} is silently corrected to {"Query": "..."}.
        if hasattr(handler, 'tool_parameters'):
            schema_props = handler.tool_parameters().get("properties", {})
            canonical_map = {k.lower(): k for k in schema_props}
            normalized = {}
            for k, v in arguments.items():
                canonical_key = canonical_map.get(k.lower(), k)
                normalized[canonical_key] = v
            arguments = normalized

        # Validate arguments
        error = handler.validate_arguments(arguments)
        if error:
            return StepResult.error_result(f"Invalid arguments: {error}")

        try:
            return handler.execute(arguments, self._execution_context)
        except Exception as e:
            logger.error(f"Tool {tool_name} failed: {e}", exc_info=True)
            return StepResult.error_result(f"Tool execution failed: {e}")

    async def _execute_tool_async(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> StepResult:
        """Async tool execution with sync fallback for legacy tools."""
        if tool_name in self._mode_profile.blocked_tools:
            mode = self._mode_profile.mode_name
            return StepResult.error_result(
                f"Tool '{tool_name}' is not available in {mode} mode. "
                f"Switch to Code mode to use this tool."
            )

        # Enforce allowed_tools whitelist (defense-in-depth against tool hallucination)
        if self.config.allowed_tools and tool_name not in self.config.allowed_tools:
            from cortex.tools.registry import ToolRegistry
            if tool_name not in ToolRegistry.ALWAYS_AVAILABLE:
                logger.warning(
                    "Blocked tool '%s' — not in allowed_tools whitelist", tool_name
                )
                return StepResult.error_result(
                    f"Tool '{tool_name}' is not allowed in this agent profile. "
                    f"Available tools: {sorted(self.config.allowed_tools)}"
                )

        handler = self.tool_registry.get_handler(tool_name)
        if not handler:
            return StepResult.error_result(f"Unknown tool: {tool_name}")

        # ── Normalize parameter names (model may output lowercase) ──
        # Build a case-insensitive map from the tool's schema so e.g.
        # {"query": "..."} is silently corrected to {"Query": "..."}.
        if hasattr(handler, 'tool_parameters'):
            schema_props = handler.tool_parameters().get("properties", {})
            # Map lowercase → canonical PascalCase for all schema keys
            canonical_map = {k.lower(): k for k in schema_props}
            normalized = {}
            for k, v in arguments.items():
                canonical_key = canonical_map.get(k.lower(), k)
                normalized[canonical_key] = v
            arguments = normalized

        error = handler.validate_arguments(arguments)
        if error:
            return StepResult.error_result(f"Invalid arguments: {error}")

        try:
            return await handler.async_execute(arguments, self._execution_context)
        except Exception as e:
            logger.error(f"Tool {tool_name} failed: {e}", exc_info=True)
            return StepResult.error_result(f"Tool execution failed: {e}")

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
            from cortex.terminal import StatefulTerminal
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
        ctx.metadata["swarm_worker_role"] = getattr(self.config, "swarm_worker_role", "") or ""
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
        from cortex.hooks import (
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
        """
        Build a readable text of the conversation for auto-summarization.

        Extracts user messages and assistant text responses, skipping
        raw tool outputs to keep the summary focused on meaningful content.
        """
        if not self._trajectory:
            return ""

        parts: list[str] = []
        for step in self._trajectory.steps:
            if step.step_type == StepType.USER_INPUT and step.output:
                parts.append(f"User: {step.output}")
            elif step.assistant_message and step.assistant_message.content:
                content = step.assistant_message.content
                if len(content) > 500:
                    content = content[:500] + "..."
                parts.append(f"Assistant: {content}")
            elif step.tool_call:
                name = step.tool_call.function.name
                out = (step.output or "")[:200]
                parts.append(f"[Tool: {name}] → {out}")

        return "\n".join(parts)

    def _save_checkpoint(self) -> None:
        """Save trajectory checkpoint to disk, keyed by cascade_id (session_id)."""
        if not self._trajectory or not self.config.checkpoint_dir:
            return
        try:
            os.makedirs(self.config.checkpoint_dir, exist_ok=True)
            # Use session_id (= cascade_id) so we can find it on restart
            file_id = self.config.session_id or self._trajectory.id
            checkpoint_path = os.path.join(
                self.config.checkpoint_dir,
                f"checkpoint_{file_id}.json",
            )
            self._trajectory.save_checkpoint(checkpoint_path)
            logger.debug(f"Saved checkpoint to {checkpoint_path}")
        except OSError as e:
            logger.warning(f"Failed to save checkpoint: {e}")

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


def register_default_tools(registry: ToolRegistry) -> None:
    """
    Register all default tools.

    Implements the core component registration during CascadeManager init.
    Registers all built-in tools (file, search, terminal, agent, analysis,
    testing/deploy, memory, utilities, multi-agent).
    """
    from cortex.tools.agent_tools import (
        AskUserQuestionTool, CoreMemoryAppendTool, CoreMemoryReplaceTool,
        FinishTool, UpdatePlanTool,
    )
    from cortex.tools.todo_tool import TodoWriteTool
    from cortex.tools.command_tools import (
        CommandStatusTool,
        RunCommandTool,
        SendCommandInputTool,
    )
    from cortex.tools.file_tools import (
        FindTool,
        ListDirectoryTool,
        ReplaceFileContentTool,
        ViewFileTool,
        WriteToFileTool,
    )
    from cortex.tools.search_tools import GrepSearchTool
    from cortex.tools.browser_tools import WebSearchTool, WebFetchTool, XiaohongshuSearchTool, XiaohongshuReadNoteTool, XiaohongshuPublishTool, GeminiGenerateImageTool, GeminiGenerateVideoTool
    from cortex.tools.advanced_tools import (
        CompileTool,
        GitCommitTool,
        LintDiffTool,
        ReadTerminalTool,
        ReadUrlContentTool,
        SearchWebTool,
        ViewCodeItemTool,
    )
    from cortex.tools.extra_tools import (
        CheckDeployStatusTool,
        ClipboardTool,
        CreateRecipeTool,
        CreateSkillTool,
        DeepThinkTool,
        DoTestingTool,
        DeployWebAppTool,
        EditNotebookTool,
        FindAllReferencesTool,
        InformTool,
        NotifyWeChatTool,
        NotifyUserTool,
        ProxyWebServerTool,
        ReadNotebookTool,
        RelatedFilesTool,
        ReportBugsTool,
        SuggestedResponsesTool,
        ViewContentChunkTool,
        ViewFileOutlineTool,
    )
    from cortex.tools.subagent import (
        GetSubagentResultTool,
        ParallelSubagentTool,
        TaskSubagentTool,
    )
    from cortex.tools.afcp_tools import (
        CreateAfcpTaskTool,
        CheckAfcpTaskTool,
    )
    from cortex.tools.memory_tools import (
        MemorySaveTool,
        MemorySearchTool,
        MemoryGetTool,
        MemoryListTool,
        MemoryDeleteTool,
        MemoryImportTool,
    )
    from cortex.tools.schedule_tools import (
        ManageScheduleTool,
        ScheduleCronTool,
        SleepTool,
    )
    from cortex.tools.work_item_tools import CreateWorkItemTool, UpdateWorkItemTool, ListWorkItemsTool
    from cortex.tools.swarm import (
        AwaitMessageTool,
        SendMessageTool,
        TeamCreateTool,
    )
    from cortex.tools.ide_tools import JumpToLineTool
    from cortex.tools.universal_browser_tools import create_all_tools as create_browser_tools
    from cortex.tools.computer_tools import ComputerTool

    from cortex.config import CascadeConfig
    config = CascadeConfig.from_env()
    search_provider = config.search_provider.strip().lower()
    if search_provider == "tavily":
        search_tool = SearchWebTool()
        fetch_tool = ReadUrlContentTool()
    else:
        search_tool = WebSearchTool()
        fetch_tool = WebFetchTool()

    tools = [
        # ── File operations (8) ──
        ViewFileTool(),
        WriteToFileTool(),
        ListDirectoryTool(),
        FindTool(),
        ReplaceFileContentTool(),
        ViewFileOutlineTool(),
        ViewContentChunkTool(),
        RelatedFilesTool(),
        # ── Search (3) ──
        GrepSearchTool(),
        search_tool,
        fetch_tool,
        XiaohongshuSearchTool(),
        XiaohongshuReadNoteTool(),
        XiaohongshuPublishTool(),
        GeminiGenerateImageTool(),
        GeminiGenerateVideoTool(),
        FindAllReferencesTool(),
        # ── Terminal (4) ──
        RunCommandTool(),
        CommandStatusTool(),
        SendCommandInputTool(),
        ReadTerminalTool(),
        # ── Agent (6) ──
        AskUserQuestionTool(),
        FinishTool(),
        UpdatePlanTool(),
        TodoWriteTool(),
        DeepThinkTool(),
        InformTool(),
        SuggestedResponsesTool(),
        # ── Code Analysis (5) ──
        ViewCodeItemTool(),
        CompileTool(),
        ReportBugsTool(),
        GitCommitTool(),
        LintDiffTool(),
        # ── Testing & deploy (3) ──
        DoTestingTool(),
        DeployWebAppTool(),
        CheckDeployStatusTool(),
        # ── Memory (8: 2 core + 6 unified) ──
        CoreMemoryAppendTool(),
        CoreMemoryReplaceTool(),
        MemorySaveTool(),
        MemorySearchTool(),
        MemoryGetTool(),
        MemoryListTool(),
        MemoryDeleteTool(),
        MemoryImportTool(),
        # ── Utilities (5) ──
        ClipboardTool(),
        ReadNotebookTool(),
        EditNotebookTool(),
        CreateRecipeTool(),
        ProxyWebServerTool(),
        # ── Multi-Agent (8) ──
        CreateAfcpTaskTool(),
        CheckAfcpTaskTool(),
        TaskSubagentTool(),
        GetSubagentResultTool(),
        ParallelSubagentTool(),
        TeamCreateTool(),
        SendMessageTool(),
        AwaitMessageTool(),
        # ── Schedule & sleep (3) ──
        SleepTool(),
        ScheduleCronTool(),
        ManageScheduleTool(),
        # ── Skill & Notify (2) ──
        CreateSkillTool(),
        NotifyUserTool(),
        NotifyWeChatTool(),
        # ── Work Items (3) ──
        CreateWorkItemTool(),
        UpdateWorkItemTool(),
        ListWorkItemsTool(),
        # ── IDE Bridge (1) ──
        JumpToLineTool(),
        # ── Universal Browser (10) ──
        *create_browser_tools(),
        # ── macOS Native Computer Use (1) ──
        ComputerTool(),
    ]


    for tool in tools:
        registry.register(tool)

    logger.info(f"Registered {len(tools)} default tools")


def register_mcp_tools(
    registry: ToolRegistry,
    mcp_manager: "MCPManager | None",
) -> int:
    """
    Register tools discovered from external MCP servers.

    Call after ``await mcp_manager.connect_all_async()`` so ``tools/list`` has run.
    The HTTP server uses this alongside :func:`register_default_tools`.
    """
    if mcp_manager is None:
        return 0
    return mcp_manager.register_tools_to_registry(registry)


async def register_mcp_tools_from_config(
    registry: ToolRegistry,
    config_dir: str | Path,
) -> "MCPManager":
    """
    Load ``.cortex/mcp.json`` (or legacy ``mcp_config.json``), connect stdio/HTTP
    servers, and register proxy tools on ``registry``.
    """
    from cortex.mcp_manager import MCPManager

    mgr = MCPManager(config_dir=str(config_dir))
    mgr.load_config()
    await mgr.connect_all_async()
    register_mcp_tools(registry, mgr)
    return mgr
