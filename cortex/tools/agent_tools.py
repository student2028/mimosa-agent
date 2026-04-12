"""
Agent interaction tools — ask_user, finish, update_plan.

Implements AskUserQuestionToolConverter, Finish, TodoListStringConverter
in the core engine.
"""

from __future__ import annotations

from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool


class AskUserQuestionTool(Tool):
    """
    Ask the user a question.

    Implements the core component.
    In the CLI, this blocks and waits for user input.
    """

    def tool_name(self) -> str:
        return "ask_user_question"

    def tool_description(self) -> str:
        return (
            "Ask the user a question when you need clarification or a decision. "
            "Use this when you are unsure about the user's intent. "
            "CRITICAL: For destructive/irreversible operations (deleting, moving, renaming files, etc.), "
            "you MUST call this tool FIRST to get user confirmation BEFORE executing the operations. "
            "NEVER execute destructive actions first and ask afterward — that defeats the purpose. "
            "NEVER include other tool calls in the same response as this tool — they would run in parallel."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Question": {
                    "type": "string",
                    "description": "The question to ask the user.",
                },
                "Options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional predefined options for the user to choose from.",
                },
            },
            "required": ["Question"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        question = arguments.get("Question", "")
        options = arguments.get("Options", [])

        if not question:
            return StepResult.error_result("Question is required", StepType.ASK_USER_QUESTION)

        # Build formatted question as tool output.
        # The Agent will include this in its streaming response,
        # which renders correctly on all channels (WebUI, Feishu, etc.)
        parts = [f"🤔 {question}"]
        if options:
            for i, opt in enumerate(options, 1):
                parts.append(f"  {i}. {opt}")

        meta = {"question": question, "awaiting_answer": True}
        if options:
            meta["options"] = options

        return StepResult(
            output="\n".join(parts),
            step_type=StepType.ASK_USER_QUESTION,
            metadata=meta,
        )


class FinishTool(Tool):
    """
    Finish the conversation.

    Implements the Finish step type in the core engine.
    Signals the executor to stop the Agent loop.
    """

    def tool_name(self) -> str:
        return "finish"

    def tool_description(self) -> str:
        return (
            "Finish the conversation and deliver your final answer to the user. "
            "You MUST include the complete answer in the Message parameter. "
            "Do NOT call this tool until you have actually answered the user's question or completed their request."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Message": {
                    "type": "string",
                    "description": "Your complete final answer to the user's question. This MUST contain the actual response content, not just 'done' or 'completed'.",
                },
            },
            "required": ["Message"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        message = arguments.get("Message", "") or ""
        if not message.strip() or message.strip().lower() in ("task completed.", "done", "completed", "finished"):
            return StepResult(
                output="Error: You must provide a substantive answer in the Message field before finishing.",
                step_type=StepType.FINISH,
                success=False,
            )
        return StepResult(
            output=message,
            step_type=StepType.FINISH,
            metadata={"is_finish": True},
        )


class UpdatePlanTool(Tool):
    """
    Update a structured plan / todo list.

    Implements TodoListStringConverter / update_plan in the core engine.
    """

    def tool_name(self) -> str:
        return "update_plan"

    def tool_description(self) -> str:
        return (
            "Update the current plan. Use this to track progress by marking "
            "steps as pending, in_progress, or completed."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "description": {"type": "string"},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed"],
                            },
                        },
                        "required": ["id", "description", "status"],
                    },
                    "description": "List of plan steps with their status.",
                },
            },
            "required": ["Steps"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        steps = arguments.get("Steps", [])
        if not steps:
            return StepResult.error_result("Steps are required", StepType.TODO_LIST)

        lines = ["Plan updated:"]
        for step in steps:
            status = step.get("status", "pending")
            icon = {"pending": "⬜", "in_progress": "🔄", "completed": "✅"}.get(status, "❓")
            lines.append(f"  {icon} [{step.get('id', '?')}] {step.get('description', '')}")

        return StepResult(
            output="\n".join(lines),
            step_type=StepType.TODO_LIST,
            metadata={"steps": steps},
        )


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

