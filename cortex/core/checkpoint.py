"""Trajectory checkpoint and prompt snapshot helpers."""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from cortex.tools.base import StepType

if TYPE_CHECKING:
    from cortex.core.engine import CascadeExecutor
    from cortex.llm.message import ChatMessage

logger = logging.getLogger(__name__)


def write_prompt_snapshot(
    executor: CascadeExecutor,
    messages: list[ChatMessage],
    tools: list[dict],
) -> None:
    from cortex.prompt.snapshot import try_write_prompt_snapshot

    executor._llm_invocation_seq += 1
    traj_id = executor._trajectory.id if executor._trajectory else None
    cs = executor._execution_context.metadata.get("cascade_session")
    cascade_id = None
    if cs is not None:
        cascade_id = getattr(cs, "cascade_id", None)
    if not cascade_id:
        cascade_id = executor._execution_context.metadata.get("conversation_id")

    max_out = executor.config.prompt.max_output_tokens or None
    try_write_prompt_snapshot(
        checkpoint_dir=executor.config.checkpoint_dir,
        messages=messages,
        tools=tools if tools else None,
        trajectory_id=traj_id,
        cascade_id=str(cascade_id) if cascade_id else None,
        invocation=executor._llm_invocation_seq,
        model=executor.config.model,
        temperature=executor.config.temperature,
        max_tokens=max_out,
    )


def build_conversation_text(executor: CascadeExecutor) -> str:
    """Build readable conversation text for auto-summarization."""
    if not executor._trajectory:
        return ""

    parts: list[str] = []
    for step in executor._trajectory.steps:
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


def save_checkpoint(executor: CascadeExecutor) -> None:
    """Save trajectory checkpoint to disk, keyed by cascade_id (session_id)."""
    if not executor._trajectory or not executor.config.checkpoint_dir:
        return
    try:
        os.makedirs(executor.config.checkpoint_dir, exist_ok=True)
        file_id = executor.config.session_id or executor._trajectory.id
        checkpoint_path = os.path.join(
            executor.config.checkpoint_dir,
            f"checkpoint_{file_id}.json",
        )
        executor._trajectory.save_checkpoint(checkpoint_path)
        logger.debug("Saved checkpoint to %s", checkpoint_path)
    except OSError as e:
        logger.warning("Failed to save checkpoint: %s", e)
