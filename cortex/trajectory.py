"""
Trajectory management — CortexTrajectory and CortexTrajectoryStep.

Implements the core component.CortexTrajectory / CortexTrajectoryStep.
Maintains a complete audit trail of every step the Agent takes, supporting:
  - Full step history with timing and metadata
  - Checkpoint serialization for crash recovery
  - Step filtering for prompt building (skip internal steps)
  - Trajectory statistics (token usage, timing, tool usage counts)
"""

from __future__ import annotations

import copy
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from cortex.llm.message import ChatMessage, ToolCall
from cortex.tools.base import StepSource, StepStatus, StepType


class TrajectoryType(str, Enum):
    """
    Type of trajectory (from CORTEX_TRAJECTORY_TYPE_*).

    Determines the execution mode and prompt configuration.
    """
    UNSPECIFIED = "unspecified"
    CASCADE = "cascade"
    DEEP_THINK = "deep_think"
    RETRIEVE_MEMORY = "retrieve_memory"
    SUPERCOMPLETE = "supercomplete"
    TOOL_CALL_PROPOSAL = "tool_call_proposal"
    LIFEGUARD = "lifeguard"
    AUTO_CASCADE_MANAGER = "auto_cascade_manager"
    SUGGEST_CODE_MAP = "suggest_code_map"


class TerminationReason(str, Enum):
    """
    Why the executor stopped (from EXECUTOR_TERMINATION_REASON_*).
    """
    UNSPECIFIED = "unspecified"
    NO_TOOL_CALL = "no_tool_call"           # LLM returned text without tool calls
    MAX_INVOCATIONS = "max_invocations"     # Hit the max step limit
    USER_CANCELED = "user_canceled"         # User canceled the run
    SUPERSEDED = "superseded"               # New request replaced this run (same session)
    HALTED_STEP = "halted_step"             # Tool requested halt
    FINISH_TOOL = "finish_tool"             # Finish tool was called
    ERROR = "error"                         # Unrecoverable error
    CONTEXT_LIMIT = "context_limit"         # Context window exceeded


@dataclass
class CortexTrajectoryStep:
    """
    A single step in the Agent's trajectory.

    Each step captures:
    - What tool was called (step_type)
    - The input arguments
    - The output result
    - Timing information
    - The LLM messages associated with this step
    """
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    step_number: int = 0
    step_type: StepType = StepType.USER_INPUT
    status: StepStatus = StepStatus.PENDING
    source: StepSource = StepSource.MODEL

    # Tool call details
    tool_call: ToolCall | None = None
    arguments: dict[str, Any] = field(default_factory=dict)
    output: str = ""
    error: str | None = None

    # Messages
    assistant_message: ChatMessage | None = None  # the LLM response that triggered this step
    tool_message: ChatMessage | None = None        # the tool result message

    # Timing
    started_at: float = 0.0
    completed_at: float = 0.0

    # Metadata
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ms(self) -> float:
        if self.started_at and self.completed_at:
            return (self.completed_at - self.started_at) * 1000
        return 0.0

    @property
    def is_internal(self) -> bool:
        """Check if this is an internal/system step that should be skipped in prompts."""
        return self.step_type in (
            StepType.CHECKPOINT, StepType.MEMORY, StepType.INFORM,
            StepType.ERROR_MESSAGE, StepType.BLOCKING,
        )

    def mark_running(self) -> None:
        self.status = StepStatus.RUNNING
        self.started_at = time.time()

    def mark_done(self, output: str) -> None:
        self.status = StepStatus.DONE
        self.output = output
        self.completed_at = time.time()

    def mark_error(self, error: str) -> None:
        self.status = StepStatus.ERROR
        self.error = error
        self.completed_at = time.time()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "step_number": self.step_number,
            "step_type": self.step_type.value,
            "status": self.status.value,
            "source": self.source.value,
            "tool_call": self.tool_call.to_dict() if self.tool_call else None,
            "assistant_message": (
                self.assistant_message.to_dict() if self.assistant_message else None
            ),
            "tool_message": self.tool_message.to_dict() if self.tool_message else None,
            "arguments": self.arguments,
            "output": self.output,
            "error": self.error,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_ms": self.duration_ms,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict) -> CortexTrajectoryStep:
        from cortex.llm.message import ChatMessage, ToolCall as TC
        tc = None
        if data.get("tool_call"):
            tc = TC.from_dict(data["tool_call"])
        assistant_message = None
        if data.get("assistant_message"):
            assistant_message = ChatMessage.from_dict(data["assistant_message"])
        tool_message = None
        if data.get("tool_message"):
            tool_message = ChatMessage.from_dict(data["tool_message"])
        raw_st = data.get("step_type", "user_input")
        try:
            step_type = StepType(raw_st)
        except ValueError:
            # Legacy checkpoints may reference removed tools (e.g. old step types).
            step_type = StepType.MCP_TOOL
        return cls(
            id=data.get("id", ""),
            step_number=data.get("step_number", 0),
            step_type=step_type,
            status=StepStatus(data.get("status", "pending")),
            source=StepSource(data.get("source", "model")),
            tool_call=tc,
            assistant_message=assistant_message,
            tool_message=tool_message,
            arguments=data.get("arguments", {}),
            output=data.get("output", ""),
            error=data.get("error"),
            started_at=data.get("started_at", 0.0),
            completed_at=data.get("completed_at", 0.0),
            metadata=data.get("metadata", {}),
        )


@dataclass
class TrajectoryStats:
    """Aggregated statistics for a trajectory."""
    total_steps: int = 0
    tool_calls: int = 0
    errors: int = 0
    total_duration_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tool_usage: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "total_steps": self.total_steps,
            "tool_calls": self.tool_calls,
            "errors": self.errors,
            "total_duration_ms": round(self.total_duration_ms, 1),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "tool_usage": self.tool_usage,
        }


class CortexTrajectory:
    """
    Complete execution trajectory — ordered history of all steps.

    Implements CortexTrajectory in the core engine.
    Supports:
    - Adding new steps
    - Checkpoint save/restore (for crash recovery)
    - Building message history for prompt construction
    - Statistics aggregation
    """

    def __init__(
        self,
        trajectory_id: str | None = None,
        trajectory_type: TrajectoryType = TrajectoryType.CASCADE,
        retain_full_steps: int = 40,
        compact_text_chars: int = 256,
    ) -> None:
        self.id = trajectory_id or uuid.uuid4().hex[:16]
        self.type = trajectory_type
        self.steps: list[CortexTrajectoryStep] = []
        self.created_at: float = time.time()
        self.termination_reason: TerminationReason = TerminationReason.UNSPECIFIED
        self._step_counter: int = 0
        self.retain_full_steps: int = max(0, retain_full_steps)
        self.compact_text_chars: int = max(32, compact_text_chars)

    def add_step(self, step: CortexTrajectoryStep) -> CortexTrajectoryStep:
        """Add a step to the trajectory."""
        self._step_counter += 1
        step.step_number = self._step_counter
        self.steps.append(step)
        self._compact_old_step_payloads()
        return step

    def _compact_old_step_payloads(self) -> None:
        """Compact payload-heavy text fields on older steps to cap memory growth."""
        if not self.steps:
            return

        keep_from = max(0, len(self.steps) - self.retain_full_steps)
        for step in self.steps[:keep_from]:
            self._compact_step_payload(step)

    def _compact_step_payload(self, step: CortexTrajectoryStep) -> None:
        if step.metadata.get("payload_compacted"):
            return

        compacted_fields: list[str] = []

        if step.step_type != StepType.USER_INPUT:
            new_output = self._compact_text(step.output, label="output")
            if new_output != step.output:
                step.output = new_output
                compacted_fields.append("output")

        new_error = self._compact_text(step.error, label="error")
        if new_error != step.error:
            step.error = new_error
            compacted_fields.append("error")

        if step.tool_message and step.tool_message.content:
            compacted_tool_content = self._compact_text(
                step.tool_message.content,
                label="tool_message",
            )
            if compacted_tool_content != step.tool_message.content:
                step.tool_message = copy.deepcopy(step.tool_message)
                step.tool_message.content = compacted_tool_content
                compacted_fields.append("tool_message")

        if compacted_fields:
            step.metadata = {
                **step.metadata,
                "payload_compacted": True,
                "compacted_fields": compacted_fields,
            }

    def _compact_text(self, text: str | None, label: str) -> str | None:
        if not text or len(text) <= self.compact_text_chars:
            return text

        preview = text[:self.compact_text_chars]
        omitted = len(text) - self.compact_text_chars
        return (
            f"{preview}\n"
            f"... [trajectory compacted {label}; omitted {omitted} chars] ..."
        )

    def create_step(
        self,
        step_type: StepType,
        source: StepSource = StepSource.MODEL,
        tool_call: ToolCall | None = None,
        arguments: dict | None = None,
    ) -> CortexTrajectoryStep:
        """Create and add a new step."""
        step = CortexTrajectoryStep(
            step_type=step_type,
            source=source,
            tool_call=tool_call,
            arguments=arguments or {},
        )
        return self.add_step(step)

    def get_last_step(self) -> CortexTrajectoryStep | None:
        """Get the most recent step."""
        return self.steps[-1] if self.steps else None

    def get_steps_by_type(self, step_type: StepType) -> list[CortexTrajectoryStep]:
        """Get all steps of a specific type."""
        return [s for s in self.steps if s.step_type == step_type]

    def get_visible_steps(self) -> list[CortexTrajectoryStep]:
        """
        Get steps visible for prompt building (skip internal ones).

        Implements the core component
        which skips checkpoint, memory, and ephemeral messages.
        """
        return [s for s in self.steps if not s.is_internal]

    @staticmethod
    def _assistant_message_key(message: ChatMessage | None) -> tuple[Any, tuple[str, ...]] | None:
        """Build a stable dedup/recovery key for an assistant message."""
        if message is None:
            return None
        tc_ids = tuple(tc.id for tc in message.tool_calls) if message.tool_calls else ()
        content_key = message.content if isinstance(message.content, str) else str(message.content)
        return (content_key, tc_ids)

    def trim_incomplete_tail_for_recovery(self) -> int:
        """Drop dangling tail steps that would serialize an invalid recovery prompt.

        Recovery can restart with a trajectory whose tail was interrupted mid-turn,
        e.g. an empty synthetic user step from a previous recovery attempt or an
        assistant tool-call batch with missing tool results. Those tails must be
        removed before building message history for the next resumed model call.
        """
        from cortex.tools.base import StepType as ST

        removed = 0
        while self.steps:
            last = self.steps[-1]

            # Previous recovery attempts may have checkpointed an empty synthetic
            # user step; that would be filtered from prompt history anyway.
            if last.step_type == ST.USER_INPUT and not str(last.output or "").strip():
                self.steps.pop()
                removed += 1
                continue

            # If a tool-call step has no tool result yet, the assistant(tool_calls)
            # message is incomplete. Drop the entire assistant batch, including any
            # sibling tool steps that share the same assistant message.
            if last.tool_call and last.tool_message is None:
                batch_key = self._assistant_message_key(last.assistant_message)
                if batch_key is None:
                    self.steps.pop()
                    removed += 1
                    continue
                while self.steps:
                    tail = self.steps[-1]
                    if self._assistant_message_key(tail.assistant_message) != batch_key:
                        break
                    self.steps.pop()
                    removed += 1
                continue

            break

        return removed

    @staticmethod
    def _format_step_arguments(arguments: Any) -> str:
        if not arguments:
            return ""
        if isinstance(arguments, str):
            return arguments
        try:
            return json.dumps(arguments, ensure_ascii=False, indent=2)
        except TypeError:
            return str(arguments)

    @staticmethod
    def _ui_step_status(status: StepStatus) -> int:
        if status == StepStatus.ERROR:
            return 5
        if status == StepStatus.CANCELED:
            return 6
        if status in (StepStatus.WAITING,):
            return 9
        if status in (StepStatus.DONE, StepStatus.HALTED, StepStatus.SKIPPING):
            return 3
        return 1

    def build_ui_messages(self) -> list[dict[str, Any]]:
        """Build a frontend-friendly transcript from trajectory steps.

        This is used by WebUI/App cold-start recovery to rebuild messages from
        checkpointed trajectory state when chat-local storage is stale or empty.
        """
        from cortex.tools.base import StepType as ST

        messages: list[dict[str, Any]] = []
        current_assistant: dict[str, Any] | None = None

        def _step_timestamp_ms(step: CortexTrajectoryStep) -> int:
            ts = step.completed_at or step.started_at or self.created_at
            return int(ts * 1000)

        def _ensure_assistant(step: CortexTrajectoryStep) -> dict[str, Any]:
            nonlocal current_assistant
            if current_assistant is None:
                current_assistant = {
                    "role": "assistant",
                    "content": "",
                    "thoughts": [],
                    "steps": [],
                    "pendingQuestion": None,
                    "pendingOptions": [],
                    "timestamp": _step_timestamp_ms(step),
                }
                messages.append(current_assistant)
            else:
                current_assistant["timestamp"] = _step_timestamp_ms(step)
            return current_assistant

        for step in self.steps:
            if step.step_type in (ST.CHECKPOINT, ST.MEMORY):
                continue

            if step.step_type == ST.USER_INPUT:
                attachments: list[str] = []
                for img in step.metadata.get("images", []) or []:
                    mime = str(img.get("mime") or "image/png")
                    base64_data = str(img.get("base64") or "")
                    if base64_data:
                        attachments.append(f"data:{mime};base64,{base64_data}")

                if step.output or attachments:
                    messages.append({
                        "role": "user",
                        "content": step.output or "",
                        "attachments": attachments,
                        "timestamp": _step_timestamp_ms(step),
                    })
                current_assistant = None
                continue

            assistant_payload = step.assistant_message
            reasoning = ""
            if assistant_payload and isinstance(assistant_payload.reasoning_content, str):
                reasoning = assistant_payload.reasoning_content.strip()
            if reasoning:
                assistant_message = _ensure_assistant(step)
                if reasoning not in assistant_message["thoughts"]:
                    assistant_message["thoughts"].append(reasoning)

            if step.tool_call:
                assistant_message = _ensure_assistant(step)
                tool_name = step.tool_call.function.name or step.step_type.value
                meta = step.metadata or {}
                ui_step: dict[str, Any] = {
                    "kind": "tool",
                    "stepIndex": step.step_number,
                    "toolType": tool_name,
                    "status": self._ui_step_status(step.status),
                    "title": tool_name,
                    "arguments": self._format_step_arguments(step.arguments),
                    "content": step.output
                    or (step.error or "")
                    or (
                        step.tool_message.content
                        if step.tool_message and isinstance(step.tool_message.content, str)
                        else ""
                    ),
                    "durationMs": round(step.duration_ms, 2) if step.duration_ms else 0.0,
                    "commandId": meta.get("command_id"),
                    "awaitingAnswer": bool(meta.get("awaiting_answer")),
                    "question": meta.get("question"),
                    "options": meta.get("options"),
                }
                assistant_message["steps"].append(ui_step)
                if ui_step["awaitingAnswer"] and isinstance(ui_step.get("question"), str):
                    assistant_message["pendingQuestion"] = ui_step["question"]
                    raw_options = ui_step.get("options")
                    assistant_message["pendingOptions"] = (
                        [str(opt) for opt in raw_options]
                        if isinstance(raw_options, list)
                        else []
                    )

            assistant_text = ""
            tool_name = step.tool_call.function.name if step.tool_call else ""
            if step.step_type == ST.INFORM and step.output.strip():
                assistant_text = step.output
            elif tool_name in ("finish", "inform") and step.output.strip():
                assistant_text = step.output
            elif assistant_payload and isinstance(assistant_payload.content, str) and assistant_payload.content.strip():
                assistant_text = assistant_payload.content
            elif step.step_type == ST.ERROR_MESSAGE and step.error and step.error.strip():
                assistant_text = f"Error: {step.error}"

            if assistant_text:
                assistant_message = _ensure_assistant(step)
                assistant_message["content"] = assistant_text

        return messages

    def build_message_history(self) -> list[ChatMessage]:
        """
        Build the conversation message history for the LLM context window.

        Iterates ALL steps (not just "visible" UI steps) so that assistant
        responses stored in INFORM steps are included. INFORM steps are
        intentionally marked internal for UI display purposes, but their
        assistant_message is essential for multi-turn conversation continuity.

        Handles:
        - USER_INPUT steps → emits a user message (multimodal if images in metadata)
        - Deduplicates assistant messages shared across multiple tool call steps
          (Gemini requires: user → assistant(tool_calls) → tool_results, no duplicates)
        - Skips purely housekeeping step types (CHECKPOINT, MEMORY) that carry
          no LLM-relevant messages.
        """
        from cortex.tools.base import StepType as ST

        # Step types that are purely internal bookkeeping and never carry
        # assistant_message / tool_message relevant to the LLM.
        _SKIP_TYPES = {ST.CHECKPOINT, ST.MEMORY}

        messages: list[ChatMessage] = []
        seen_assistant_keys: set = set()  # content-based dedup

        for step in self.steps:
            if step.step_type in _SKIP_TYPES:
                continue

            # Emit user message for USER_INPUT steps
            if step.step_type == ST.USER_INPUT and step.output:
                images: list[dict] = step.metadata.get("images", [])
                if images:
                    # Reconstruct multimodal content: text + image parts
                    parts: list[dict] = [{"type": "text", "text": step.output}]
                    for img in images:
                        parts.append({
                            "type": "image_url",
                            "image_url": {"url": f"data:{img['mime']};base64,{img['base64']}"},
                        })
                    messages.append(ChatMessage.user(parts))
                else:
                    messages.append(ChatMessage.user(step.output))
                continue

            # Deduplicate assistant messages (multiple tool call steps may
            # share the same assistant_message from a single LLM response).
            # Use content-based key instead of id() so it works after
            # checkpoint restore where objects are recreated.
            if step.assistant_message:
                msg = step.assistant_message
                dedup_key = self._assistant_message_key(msg)
                if dedup_key not in seen_assistant_keys:
                    seen_assistant_keys.add(dedup_key)
                    messages.append(msg)

            if step.tool_message:
                messages.append(step.tool_message)

        return messages

    @property
    def stats(self) -> TrajectoryStats:
        """Compute stats dynamically from current step states."""
        s = TrajectoryStats()
        for step in self.steps:
            s.total_steps += 1
            if step.tool_call:
                s.tool_calls += 1
                name = step.tool_call.function.name
                s.tool_usage[name] = s.tool_usage.get(name, 0) + 1
            if step.status == StepStatus.ERROR:
                s.errors += 1
            s.total_duration_ms += step.duration_ms
        return s

    # ── Checkpoint (crash recovery) ──

    def save_checkpoint(self, path: str) -> None:
        """
        Save trajectory checkpoint to disk.

        Implements the core component step type which persists
        trajectory state for recovery after crashes.
        """
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = {
            "id": self.id,
            "type": self.type.value,
            "created_at": self.created_at,
            "termination_reason": self.termination_reason.value,
            "step_counter": self._step_counter,
            "retain_full_steps": self.retain_full_steps,
            "compact_text_chars": self.compact_text_chars,
            "steps": [s.to_dict() for s in self.steps],
            "stats": self.stats.to_dict(),
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    @classmethod
    def load_checkpoint(cls, path: str) -> CortexTrajectory:
        """Load a trajectory from a checkpoint file."""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        traj = cls(
            trajectory_id=data.get("id"),
            trajectory_type=TrajectoryType(data.get("type", "cascade")),
            retain_full_steps=data.get("retain_full_steps", 40),
            compact_text_chars=data.get("compact_text_chars", 256),
        )
        traj.created_at = data.get("created_at", time.time())
        traj.termination_reason = TerminationReason(
            data.get("termination_reason", "unspecified")
        )
        traj._step_counter = data.get("step_counter", 0)

        for step_data in data.get("steps", []):
            step = CortexTrajectoryStep.from_dict(step_data)
            traj.steps.append(step)

        traj._compact_old_step_payloads()

        return traj

    def __len__(self) -> int:
        return len(self.steps)

    def __repr__(self) -> str:
        return (
            f"CortexTrajectory(id={self.id}, type={self.type.value}, "
            f"steps={len(self.steps)}, terminated={self.termination_reason.value})"
        )
