import os
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from afcp.protocol import TaskBoard


class CreateAfcpTaskTool(Tool):
    """
    Creates a new task in the Agent File-based Communication Protocol (AFCP) inbox.
    Used for delegating large/complex tasks to an external target (e.g. 'claw-code').
    """

    def tool_name(self) -> str:
        return "create_afcp_task"

    def tool_description(self) -> str:
        return (
            "Delegates a complex coding task to an external agent via AFCP. "
            "Use this to offload big refactors or feature creations to 'claw-code'. "
            "Returns the task_id. You can poll the status later using 'check_afcp_task'. "
            "The task board is `.agent-tasks` under the first configured workspace path (or cwd)."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "TargetAgent": {
                    "type": "string",
                    "description": "The target adapter name, e.g. 'claw-code'",
                    "default": "claw-code",
                },
                "Instruction": {
                    "type": "string",
                    "description": "Detailed prompt describing what needs to be done.",
                },
                "ContextFiles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of relevant file paths.",
                },
            },
            "required": ["Instruction"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        instruction = arguments.get("Instruction")
        if not instruction:
            return StepResult.error_result("Instruction is required", StepType.TASK_SUBAGENT)

        target = arguments.get("TargetAgent", "claw-code")
        context_files = arguments.get("ContextFiles", [])

        parent_config = context.get("config")
        cwd = os.getcwd()
        if parent_config and hasattr(parent_config, "workspace_paths") and parent_config.workspace_paths:
            cwd = parent_config.workspace_paths[0]

        # Use centralized user home task board
        board_dir = os.path.abspath(os.path.expanduser("~/.agent-tasks"))
        board = TaskBoard(board_dir)

        payload = {
            "instruction": instruction,
            "context_files": context_files,
            "working_dir": cwd,
        }

        task_id = board.create_task("agent:cortex", target, payload)

        return StepResult(
            output=(
                "Task successfully posted to AFCP inbox.\n"
                f"Task ID: `{task_id}`\nTarget: `{target}`\n\n"
                "Use `check_afcp_task` with this ID later to see the results."
            ),
            step_type=StepType.TASK_SUBAGENT,
            metadata={"task_id": task_id},
        )


class CheckAfcpTaskTool(Tool):
    """
    Checks the status and result of a previously created AFCP task.
    """

    def tool_name(self) -> str:
        return "check_afcp_task"

    def tool_description(self) -> str:
        return (
            "Checks the current status of an AFCP task (pending in inbox, claimed, blocked, done, failed). "
            "If it is 'done' or 'failed', you will get the execution summary. "
            "Uses `.agent-tasks` under the first workspace path (same as create_afcp_task)."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "TaskId": {
                    "type": "string",
                    "description": "The task_id to check.",
                }
            },
            "required": ["TaskId"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        task_id = arguments.get("TaskId")
        if not task_id:
            return StepResult.error_result("TaskId is required", StepType.TASK_SUBAGENT)

        parent_config = context.get("config")
        cwd = os.getcwd()
        # Use centralized user home task board
        board_dir = os.path.abspath(os.path.expanduser("~/.agent-tasks"))
        board = TaskBoard(board_dir)

        task_data = None
        current_state = "unknown"
        for state in TaskBoard.STATES:
            try:
                task_data = board.read_task(task_id, state)
                current_state = state
                break
            except FileNotFoundError:
                pass

        if not task_data:
            return StepResult.error_result(
                f"Task '{task_id}' not found on the TaskBoard.", StepType.TASK_SUBAGENT
            )

        # Folder name is canonical; inbox JSON still uses status "pending".
        if current_state == "inbox":
            display_status = "pending"
        else:
            display_status = task_data.get("status") or current_state

        result_text = (
            f"**Task ID:** {task_id}\n**Status:** {str(display_status).upper()}\n"
            f"**Column:** `{current_state}`\n"
        )

        if current_state == "inbox" or display_status == "pending":
            result_text += "The task is waiting in the inbox. No sidecar has picked it up yet."
        elif display_status == "claimed":
            worker = task_data.get("assigned_to", "Unknown")
            result_text += f"The task is currently being executed by worker `{worker}`."
        elif display_status == "blocked":
            reason = task_data.get("blocked_reason", "No reason provided.")
            result_text += (
                f"\n**BLOCKING ISSUE:**\n```\n{reason}\n```\n\n"
                "The agent requires human or main-agent intervention."
            )
        elif display_status in ("done", "failed"):
            res = task_data.get("result", {})
            summary = res.get("summary", "No summary output.")
            result_text += f"\n**Execution Output Summary:**\n```\n{summary}\n```"

        return StepResult(output=result_text, step_type=StepType.TASK_SUBAGENT)
