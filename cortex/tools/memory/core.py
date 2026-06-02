"""
Core memory tools.
"""

from __future__ import annotations
from typing import Any
from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

class CoreMemoryAppendTool(Tool):
    """Append content to a core memory block."""

    def tool_name(self) -> str:
        return "core_memory_append"

    def tool_description(self) -> str:
        return (
            "Append new information to a CORE MEMORY block. "
            "Core memory is a small notepad that is ALWAYS visible in your context. "
            "Use 'human' for essential facts about the user (name, preferences, role). "
            "Use 'project' for essential project facts (language, framework, conventions). "
            "Keep entries very concise — core memory has a strict character limit. "
            "For detailed or situational knowledge, use save_memory (archival) instead."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Label": {
                    "type": "string",
                    "enum": ["human", "project"],
                    "description": "Which core memory block to append to.",
                },
                "Content": {
                    "type": "string",
                    "description": "The content to append. Be concise.",
                },
            },
            "required": ["Label", "Content"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        label = arguments.get("Label", "")
        content = arguments.get("Content", "")

        if not label or not content:
            return StepResult.error_result("Label and Content are required", StepType.MEMORY)

        mm = context.memory_manager
        if not mm or not mm.core_memory:
            return StepResult.error_result("Core memory not initialized.", StepType.MEMORY)

        try:
            new_content = mm.core_memory.append(label, content)
            revision = mm.core_memory.get_block_revision(label)
            return StepResult(
                output=(
                    f"Core memory [{label}] updated at revision {revision}. "
                    f"Current content:\n{new_content}"
                ),
                step_type=StepType.MEMORY,
                metadata={"label": label, "length": len(new_content), "revision": revision},
            )
        except ValueError as e:
            return StepResult.error_result(str(e), StepType.MEMORY)


class CoreMemoryReplaceTool(Tool):
    """Replace content in a core memory block."""

    def tool_name(self) -> str:
        return "core_memory_replace"

    def tool_description(self) -> str:
        return (
            "Replace specific content within a CORE MEMORY block. "
            "Use this to update outdated facts or condense verbose entries "
            "in your always-visible notepad. "
            "You must specify the exact old content to find and replace. "
            "Provide ExpectedRevision when available to prevent overwriting a stale read."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Label": {
                    "type": "string",
                    "enum": ["human", "project"],
                    "description": "Which core memory block to edit.",
                },
                "OldContent": {
                    "type": "string",
                    "description": "The exact content to find and replace.",
                },
                "NewContent": {
                    "type": "string",
                    "description": "The replacement content. Can be empty to delete.",
                },
                "ExpectedRevision": {
                    "type": "integer",
                    "description": (
                        "Optional optimistic-concurrency guard. If provided, the "
                        "replace will fail unless the block is still at this revision."
                    ),
                },
            },
            "required": ["Label", "OldContent", "NewContent"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        label = arguments.get("Label", "")
        old_content = arguments.get("OldContent", "")
        new_content = arguments.get("NewContent", "")
        expected_revision = arguments.get("ExpectedRevision")

        if not label or not old_content:
            return StepResult.error_result("Label and OldContent are required", StepType.MEMORY)

        mm = context.memory_manager
        if not mm or not mm.core_memory:
            return StepResult.error_result("Core memory not initialized.", StepType.MEMORY)

        try:
            updated = mm.core_memory.replace(
                label,
                old_content,
                new_content,
                expected_revision=expected_revision,
            )
            revision = mm.core_memory.get_block_revision(label)
            return StepResult(
                output=(
                    f"Core memory [{label}] updated at revision {revision}. "
                    f"Current content:\n{updated}"
                ),
                step_type=StepType.MEMORY,
                metadata={"label": label, "length": len(updated), "revision": revision},
            )
        except ValueError as e:
            return StepResult.error_result(str(e), StepType.MEMORY)
