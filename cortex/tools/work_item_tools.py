"""Arena work-item (DAG task) management tools.

Provides create, update, and list tools for managing decomposed task DAGs
within an Arena's work breakdown structure.
"""
import logging
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, Tool

logger = logging.getLogger(__name__)


class CreateWorkItemTool(Tool):
    def tool_name(self) -> str:
        return "create_work_item"

    def tool_description(self) -> str:
        return (
            "Create a new DAG work item (task) in the current Arena. "
            "Use this to decompose a complex goal into smaller tasks with dependencies. "
            "You MUST provide the current arena_id which you can find in your system prompt."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "arena_id": {
                    "type": "string",
                    "description": "The ID of the arena where the task belongs."
                },
                "title": {
                    "type": "string",
                    "description": "Short title of the task."
                },
                "description": {
                    "type": "string",
                    "description": "Detailed description of what needs to be done."
                },
                "depends_on": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of work_item_id that must be COMPLETED before this task can start."
                },
                "assigned_agent_profile_id": {
                    "type": "string",
                    "description": "Optional profile ID of the agent who should do this."
                }
            },
            "required": ["arena_id", "title"]
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        arena_id = arguments.get("arena_id", "")
        if not arena_id:
            return StepResult.error_result("Missing arena_id")
            
        from cortex.arena import get_arena_manager
        arena = get_arena_manager().get_arena(arena_id)
        if not arena:
            return StepResult.error_result(f"Arena not found: {arena_id}")

        try:
            item = arena.add_work_item(
                title=arguments.get("title", "Untitled Task"),
                description=arguments.get("description", ""),
                assigned_agent_profile_id=arguments.get("assigned_agent_profile_id", ""),
                depends_on=arguments.get("depends_on", [])
            )
            return StepResult(output=f"Successfully created WorkItem. ID: {item.work_item_id}\nStatus: {item.status.value}")
        except (OSError, ValueError, KeyError) as e:
            logger.error(f"Failed to create work item: {e}")
            return StepResult.error_result(str(e))


class UpdateWorkItemTool(Tool):
    def tool_name(self) -> str:
        return "update_work_item_status"

    def tool_description(self) -> str:
        return (
            "Update the status of a DAG work item. "
            "Use this to mark a task as 'completed' when you have finished it, "
            "or 'failed' if it cannot be done."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "arena_id": {
                    "type": "string",
                    "description": "The ID of the arena where the task belongs."
                },
                "work_item_id": {
                    "type": "string",
                    "description": "The ID of the work item."
                },
                "status": {
                    "type": "string",
                    "enum": ["pending", "ready", "in_progress", "blocked", "review", "completed", "failed", "cancelled"],
                    "description": "The new status of the work item."
                }
            },
            "required": ["arena_id", "work_item_id", "status"]
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        arena_id = arguments.get("arena_id", "")
        work_item_id = arguments.get("work_item_id", "")
        status = arguments.get("status", "")
        
        if not arena_id or not work_item_id or not status:
            return StepResult.error_result("Missing required arguments (arena_id, work_item_id, status)")

        from cortex.arena import get_arena_manager
        arena = get_arena_manager().get_arena(arena_id)
        if not arena:
            return StepResult.error_result(f"Arena not found: {arena_id}")

        try:
            item = arena.update_work_item(work_item_id, status=status)
            # Report any newly unlocked items
            ready = arena.get_ready_work_items()
            ready_info = ""
            if ready:
                ready_titles = ", ".join(f"'{w.title}' ({w.work_item_id})" for w in ready)
                ready_info = f"\nReady items: {ready_titles}"
            return StepResult(output=f"Successfully updated WorkItem {item.work_item_id} to status: {item.status.value}{ready_info}")
        except (KeyError, ValueError) as e:
            return StepResult.error_result(str(e))
        except (OSError, RuntimeError) as e:
            logger.error(f"Failed to update work item: {e}")
            return StepResult.error_result(str(e))


class ListWorkItemsTool(Tool):
    """Allow agents to inspect the current DAG state of all work items."""

    def tool_name(self) -> str:
        return "list_work_items"

    def tool_description(self) -> str:
        return (
            "List all work items (tasks) in the current Arena's DAG. "
            "Shows each task's ID, title, status, and dependencies. "
            "Use this to understand what needs to be done next."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "arena_id": {
                    "type": "string",
                    "description": "The ID of the arena to inspect."
                },
                "status_filter": {
                    "type": "string",
                    "enum": ["all", "ready", "pending", "in_progress", "completed", "failed"],
                    "description": "Optional filter by status. Defaults to 'all'."
                }
            },
            "required": ["arena_id"]
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        arena_id = arguments.get("arena_id", "")
        if not arena_id:
            return StepResult.error_result("Missing arena_id")

        from cortex.arena import get_arena_manager
        arena = get_arena_manager().get_arena(arena_id)
        if not arena:
            return StepResult.error_result(f"Arena not found: {arena_id}")

        status_filter = arguments.get("status_filter", "all")
        items = list(arena.work_items.values())

        if status_filter and status_filter != "all":
            items = [i for i in items if i.status.value == status_filter]

        if not items:
            return StepResult(output=f"No work items found (filter: {status_filter}).")

        lines = [f"Work Items ({len(items)} total, filter: {status_filter}):"]
        for item in items:
            deps_str = ", ".join(item.depends_on) if item.depends_on else "none"
            lines.append(
                f"  [{item.status.value.upper():12s}] {item.work_item_id}: {item.title}"
                f"  (depends_on: {deps_str})"
            )

        return StepResult(output="\n".join(lines))
