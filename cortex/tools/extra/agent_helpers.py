"""Agent helper tools: deep think, inform, recipes, bug reports."""

from __future__ import annotations

import json
import os
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.utils.lint_helpers import bug_report_commands, detect_language, run_commands


class DeepThinkTool(Tool):
    """Internal reflection / deep thinking tool."""

    def tool_name(self) -> str:
        return "deep_think"

    def tool_description(self) -> str:
        return (
            "Use this tool to think deeply about a complex problem, plan, or decision. "
            "Write your reasoning as the Thought parameter. The output is your thought echoed back. "
            "Use this when you need to reason through a problem before taking action."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Thought": {"type": "string", "description": "Your detailed reasoning or analysis."},
                "Category": {"type": "string", "description": "Category: planning, debugging, design, analysis."},
            },
            "required": ["Thought"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        thought = arguments.get("Thought", "")
        category = arguments.get("Category", "general")
        return StepResult(
            output=f"[Deep Think - {category}]\n{thought}",
            step_type=StepType.DEEP_THINK,
            metadata={"category": category, "length": len(thought)},
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 12. Inform
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class InformTool(Tool):
    """Send a notification to the user without waiting for a reply."""

    def tool_name(self) -> str:
        return "inform"

    def tool_description(self) -> str:
        return (
            "Send a progress update or notification to the user without waiting for a response. "
            "Use this for status updates during long-running operations."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Message": {"type": "string", "description": "The message to display to the user."},
            },
            "required": ["Message"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        message = arguments.get("Message", "")
        return StepResult(output=f"[ℹ️ Info] {message}", step_type=StepType.INFORM)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 13. Suggested Responses
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class SuggestedResponsesTool(Tool):
    """Suggest follow-up actions or questions."""

    def tool_name(self) -> str:
        return "suggested_responses"

    def tool_description(self) -> str:
        return "Suggest potential follow-up questions or actions the user might want to take next."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Suggestions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of suggested follow-up actions.",
                },
            },
            "required": ["Suggestions"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        suggestions = arguments.get("Suggestions", [])
        formatted = "\n".join(f"  💡 {s}" for s in suggestions)
        return StepResult(
            output=f"Suggested next steps:\n{formatted}",
            step_type=StepType.SUGGESTED_RESPONSES,
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 14. Create Recipe
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class CreateRecipeTool(Tool):
    """Create a reusable recipe/template file."""

    def tool_name(self) -> str:
        return "create_recipe"

    def tool_description(self) -> str:
        return (
            "Create a reusable recipe — a template of steps that can be replayed later. "
            "Saves as a JSON file with name, description, and steps."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Name": {"type": "string", "description": "Recipe name."},
                "Description": {"type": "string", "description": "What the recipe does."},
                "Steps": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of step descriptions.",
                },
                "SavePath": {"type": "string", "description": "Where to save the recipe file."},
            },
            "required": ["Name", "Steps"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        name = arguments.get("Name", "")
        desc = arguments.get("Description", "")
        steps = arguments.get("Steps", [])
        save_path = arguments.get("SavePath", "")

        if not save_path:
            save_path = os.path.join(
                context.workspace_paths[0] if context.workspace_paths else os.getcwd(),
                ".recipes",
                f"{name.lower().replace(' ', '_')}.json",
            )

        recipe = {
            "name": name,
            "description": desc,
            "steps": steps,
            "version": "1.0",
        }

        try:
            os.makedirs(os.path.dirname(save_path), exist_ok=True)
            with open(save_path, "w") as f:
                json.dump(recipe, f, indent=2, ensure_ascii=False)

            return StepResult(
                output=f"Recipe '{name}' saved to {save_path} ({len(steps)} steps)",
                step_type=StepType.CREATE_RECIPE,
            )
        except (OSError, json.JSONDecodeError) as e:
            return StepResult.error_result(f"Failed to create recipe: {e}", StepType.CREATE_RECIPE)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 15. Report Bugs
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ReportBugsTool(Tool):
    """Check for common bugs/issues in code."""

    def tool_name(self) -> str:
        return "report_bugs"

    def tool_description(self) -> str:
        return (
            "Run static analysis to find potential bugs in a file or project. "
            "Uses pylint, pyflakes, or language-specific linters."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {"type": "string", "description": "File or directory to check."},
                "Language": {"type": "string", "description": "Language hint (python, javascript, etc.)"},
            },
            "required": ["FilePath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        lang_hint = arguments.get("Language", "")

        if not filepath:
            return StepResult.error_result("FilePath is required", StepType.REPORT_BUGS)

        lang = detect_language(filepath, lang_hint)
        cmds = bug_report_commands(lang, filepath)
        results = run_commands(cmds)

        return StepResult(
            output=(
                f"Bug report for {filepath}:\n\n" + "\n\n".join(results)
                if results
                else "No linters available"
            ),
            step_type=StepType.REPORT_BUGS,
        )
