"""
Cortex Engine — CascadeExecutor, the heart of the Agent loop.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Callable

from cortex.config.settings import CascadeConfig, CascadeRunStatus
from cortex.core.errors import friendly_error_message
from cortex.core.registration import register_default_tools, register_mcp_tools, register_mcp_tools_from_config
from cortex.core import checkpoint, llm_invoke, prompt_builder, run_loop, token_budget, tool_runner
from cortex.core import turn_lifecycle
from cortex.llm.budget import append_marathon_budget_to_messages
from cortex.llm.client import CompletionResult, LLMClient
from cortex.llm.message import ChatMessage
from cortex.memory.manager import MemoryManager
from cortex.tools.base import ExecutionContext, StepResult, StepType, resolve_step_type
from cortex.tools.registry import ToolRegistry
from cortex.state.trajectory import (
    CortexTrajectory,
    CortexTrajectoryStep,
    TerminationReason,
)

logger = logging.getLogger(__name__)


class CascadeExecutor:
    """Core Agent execution engine."""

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

        self._on_step_start = on_step_start
        self._on_step_complete = on_step_complete
        self._on_llm_response = on_llm_response
        self._on_llm_chunk = on_llm_chunk

        self._status = CascadeRunStatus.IDLE
        self._canceled = False
        self._cancel_superseded = False
        self._trajectory: CortexTrajectory | None = None
        self._terminal = None
        self._execution_context = self._create_execution_context()
        self.child_executors: list[CascadeExecutor] = []
        self._current_tasks = set()

        from cortex.prompt.modes import get_mode_profile
        self._mode_profile = get_mode_profile(config.mode, config.workspace_paths)

        self._total_prompt_tokens = 0
        self._total_completion_tokens = 0
        self._last_prompt_tokens = 0
        self._last_completion_tokens = 0
        self._last_compaction_flush_fingerprint: str | None = None
        self.__utility_llm_client: LLMClient | None = None
        self._llm_invocation_seq: int = 0

    @property
    def status(self) -> CascadeRunStatus:
        return self._status

    @property
    def mode(self) -> str:
        return self.config.mode

    def set_mode(self, mode: str) -> None:
        from cortex.prompt.modes import get_mode_profile
        self.config.mode = mode
        self._mode_profile = get_mode_profile(mode, self.config.workspace_paths)
        logger.info("Mode switched to: %s", self._mode_profile.mode_name)

    @property
    def trajectory(self) -> CortexTrajectory | None:
        return self._trajectory

    def cancel(self, *, superseded: bool = False) -> None:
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
                logger.warning("Failed to cancel task: %s", e)
        for child in self.child_executors:
            try:
                child.cancel(superseded=superseded)
            except Exception as e:
                logger.warning("Failed to cancel child executor: %s", e)

    def execute(
        self,
        user_input: str,
        active_files: list[str] | None = None,
        images: list[dict] | None = None,
    ) -> str:
        start_time = turn_lifecycle.begin_turn(self, user_input, active_files, images)
        try:
            return self._run_loop(user_input, active_files)
        except Exception as e:
            if self._trajectory:
                self._trajectory.termination_reason = TerminationReason.ERROR
            logger.error("Cascade failed: %s", e, exc_info=True)
            return friendly_error_message(e)
        finally:
            turn_lifecycle.finalize_turn(self, start_time)
            turn_lifecycle.run_post_turn_cleanup_sync(self)

    async def execute_async(
        self,
        user_input: str,
        active_files: list[str] | None = None,
        images: list[dict] | None = None,
    ) -> str:
        start_time = turn_lifecycle.begin_turn(self, user_input, active_files, images)
        try:
            return await self._run_loop_async(user_input, active_files)
        except Exception as e:
            if self._trajectory:
                self._trajectory.termination_reason = TerminationReason.ERROR
            logger.error("Cascade failed: %s", e, exc_info=True)
            return friendly_error_message(e)
        finally:
            turn_lifecycle.finalize_turn(self, start_time)
            trajectory, memory_manager, config, conv_text, history = (
                turn_lifecycle.snapshot_turn_for_cleanup(self)
            )
            turn_lifecycle.schedule_async_post_turn_cleanup(
                self,
                trajectory=trajectory,
                memory_manager=memory_manager,
                config=config,
                conv_text=conv_text,
                history_messages=history,
            )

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
        return resolve_step_type(tool_name)

    def _create_llm_client(self) -> LLMClient:
        return LLMClient(
            api_key=self.config.api_key,
            api_base=self.config.api_base,
            default_model=self.config.model,
            timeout=self.config.step_timeout_seconds,
        )

    def _get_utility_llm_client(self) -> LLMClient:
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
        if self._terminal is None:
            from cortex.utils.terminal import StatefulTerminal
            cwd = self.config.workdir or (
                self.config.workspace_paths[0] if self.config.workspace_paths else os.getcwd()
            )
            try:
                self._terminal = StatefulTerminal(cwd)
                logger.info(
                    "StatefulTerminal initialized (id=%s, cwd=%s)",
                    self._terminal.id,
                    cwd,
                )
            except (OSError, RuntimeError) as e:
                logger.warning(
                    "Failed to create StatefulTerminal: %s. Commands will use subprocess fallback.",
                    e,
                )

        ctx = ExecutionContext(
            workspace_paths=self.config.workspace_paths,
            cwd=self._terminal.get_cwd() if self._terminal else (
                self.config.workdir or (
                    self.config.workspace_paths[0] if self.config.workspace_paths else os.getcwd()
                )
            ),
            allowed_paths=self.config.allowed_paths,
            memory_manager=self.memory_manager,
            config=self.config,
            tool_registry=self.tool_registry,
            shared_terminal=self._terminal,
        )
        ctx.metadata["llm_client"] = self.llm_client
        ctx.metadata["model"] = self.config.model
        ctx.metadata["server_port"] = int(os.environ.get("PORT", 8000))
        ctx.metadata["executor"] = self
        return ctx

    def _inject_marathon_token_budget_if_needed(self, messages: list[ChatMessage]) -> None:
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


_friendly_error_message = friendly_error_message
__all__ = [
    "CascadeExecutor",
    "_friendly_error_message",
    "friendly_error_message",
    "register_default_tools",
    "register_mcp_tools",
    "register_mcp_tools_from_config",
]
