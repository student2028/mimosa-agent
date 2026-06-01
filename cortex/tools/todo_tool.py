"""
Session-scoped todo list — TodoWrite-style tool for long-running agents.

Persists items in ExecutionContext.metadata['todo_list'] for the CascadeSession.
"""

from __future__ import annotations

from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

_TODO_DESC = """Use this tool to create and manage a structured task list for your current coding session. This helps you track progress, organize complex tasks, and demonstrate thoroughness to the user.
It also helps the user understand the progress of the task and overall progress of their requests.

## When to Use This Tool
Use this tool proactively in these scenarios:
1. Complex multi-step tasks - When a task requires 3 or more distinct steps or actions
2. Non-trivial and complex tasks - Tasks that require careful planning or multiple operations
3. User explicitly requests todo list - When the user directly asks you to use the todo list
4. User provides multiple tasks - When users provide a list of things to be done (numbered or comma-separated)
5. After receiving new instructions - Immediately capture user requirements as todos
6. When you start working on a task - Mark it as in_progress BEFORE beginning work. Ideally you should only have one todo as in_progress at a time
7. After completing a task - Mark it as completed and add any new follow-up tasks discovered during implementation

## When NOT to Use This Tool
Skip using this tool when:
1. There is only a single, straightforward task
2. The task is trivial and tracking it provides no organizational benefit
3. The task can be completed in less than 3 trivial steps
4. The task is purely conversational or informational

NOTE that you should not use this tool if there is only one trivial task to do. In this case you are better off just doing the task directly.

## Task States and Management

1. **Task States**: Use these states to track progress:
   - pending: Task not yet started
   - in_progress: Currently working on (limit to ONE task at a time)
   - completed: Task finished successfully

   **IMPORTANT**: Task descriptions must have two forms:
   - content: The imperative form describing what needs to be done (e.g., "Run tests", "Build the project")
   - activeForm: The present continuous form shown during execution (e.g., "Running tests", "Building the project")

2. **Task Management**:
   - Update task status in real-time as you work
   - Mark tasks complete IMMEDIATELY after finishing (don't batch completions)
   - Exactly ONE task must be in_progress at any time (not less, not more)
   - Complete current tasks before starting new ones
   - Remove tasks that are no longer relevant from the list entirely

3. **Task Completion Requirements**:
   - ONLY mark a task as completed when you have FULLY accomplished it
   - If you encounter errors, blockers, or cannot finish, keep the task as in_progress
   - When blocked, create a new task describing what needs to be resolved
   - Never mark a task as completed if: tests are failing, implementation is partial, etc.

When in doubt, use this tool. Being proactive with task management demonstrates attentiveness and ensures you complete all requirements successfully.

Update the todo list for the current session. To be used proactively and often to track progress and pending tasks. Make sure that at least one task is in_progress at all times. Always provide both content (imperative) and activeForm (present continuous) for each task.

CRITICAL: If there are any `pending` or `in_progress` tasks in your todo list, you MUST NOT stop generating. You must immediately call the appropriate tool to execute the next task. Ending your response with plain text without calling a tool when tasks are pending is strictly forbidden."""

def _ensure_list(ctx: ExecutionContext) -> list[dict[str, Any]]:
    raw = ctx.metadata.get("todo_list")
    if not isinstance(raw, list):
        raw = []
        ctx.metadata["todo_list"] = raw
    return raw


def _next_id(items: list[dict[str, Any]]) -> int:
    if not items:
        return 1
    return max(int(x.get("id", 0) or 0) for x in items) + 1


class TodoWriteTool(Tool):
    """Private notepad: add, list, complete, reset — stored in context.metadata."""

    def tool_name(self) -> str:
        return "todo_write"

    def tool_description(self) -> str:
        return _TODO_DESC

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "description": "The complete, updated list of all tasks. You MUST pass the ENTIRE list every time, including completed and pending items.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {
                                "type": "string",
                                "description": "The imperative form describing what needs to be done (e.g., 'Run tests')."
                            },
                            "activeForm": {
                                "type": "string",
                                "description": "The present continuous form shown during execution (e.g., 'Running tests')."
                            },
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed"],
                                "description": "The status of the task."
                            }
                        },
                        "required": ["content", "activeForm", "status"]
                    }
                }
            },
            "required": ["todos"],
        }

    def validate_arguments(self, arguments: dict[str, Any]) -> str | None:
        todos = arguments.get("todos")
        if not isinstance(todos, list):
            return "todos must be a list of task objects."
        for t in todos:
            if not isinstance(t, dict):
                return "Each todo must be an object."
            if "content" not in t or "activeForm" not in t or "status" not in t:
                return "Each todo must have content, activeForm, and status."
            if t["status"] not in ("pending", "in_progress", "completed"):
                return "status must be pending, in_progress, or completed."
        return None

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        todos = arguments.get("todos", [])
        
        # Replace the entire list
        context.metadata["todo_list"] = todos

        if not todos:
            return StepResult(
                output="Todo list is empty.",
                step_type=StepType.TODO_WRITE,
                metadata={"todo_list": []},
            )

        lines = ["Current Todo List:"]
        stats = {"pending": 0, "in_progress": 0, "completed": 0}

        for i, task in enumerate(todos, 1):
            st = task.get("status", "pending")
            stats[st] = stats.get(st, 0) + 1
            if st == "completed":
                mark = "✅"
            elif st == "in_progress":
                mark = "⏳"
            else:
                mark = "⬜"
                
            active = task.get("activeForm", "")
            content = task.get("content", "")
            
            # Display active form if in progress, otherwise content
            display_text = active if st == "in_progress" else content
            lines.append(f"  {mark} [{i}] {display_text} ({st})")

        summary = f"\nStats: {stats['completed']} completed, {stats['in_progress']} in_progress, {stats['pending']} pending."
        lines.append(summary)

        return StepResult(
            output="\n".join(lines),
            step_type=StepType.TODO_WRITE,
            metadata={"todo_list": todos},
        )


TOOLS = [TodoWriteTool()]
