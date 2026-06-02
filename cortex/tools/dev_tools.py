"""Development tools (compile, git, lint)."""

from __future__ import annotations

import os
import subprocess
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.utils.lint_helpers import compile_command


class CompileTool(Tool):
    """Run a linter or compiler check."""

    def tool_name(self) -> str:
        return "compile"

    def tool_description(self) -> str:
        return (
            "Run a compile or lint check on a file. "
            "Supports Python (pylint/pyflakes), JavaScript/TypeScript (tsc), and more."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {
                    "type": "string",
                    "description": "Absolute path to the file to check.",
                },
                "Language": {
                    "type": "string",
                    "description": "Language (python, javascript, typescript, go, rust).",
                    "default": "python",
                },
            },
            "required": ["FilePath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        lang = arguments.get("Language", "python").lower()

        if not filepath or not os.path.exists(filepath):
            return StepResult.error_result(f"File not found: {filepath}", StepType.COMPILE)

        cmd = compile_command(lang, filepath)
        if not cmd:
            return StepResult(
                output=f"No linter configured for {lang}",
                step_type=StepType.COMPILE,
            )

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0:
                return StepResult(
                    output=f"Compile check passed for {filepath}",
                    step_type=StepType.COMPILE,
                )
            errors = result.stderr or result.stdout
            return StepResult(
                output=f"Compile errors in {filepath}:\n{errors[:2000]}",
                success=False,
                step_type=StepType.COMPILE,
            )
        except FileNotFoundError:
            return StepResult(
                output=f"Linter for {lang} not installed",
                step_type=StepType.COMPILE,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Compile check failed: {e}", StepType.COMPILE)


class GitCommitTool(Tool):
    """Create a git commit."""

    def tool_name(self) -> str:
        return "git_commit"

    def tool_description(self) -> str:
        return (
            "Stage and commit changes to git. "
            "Optionally specify files to stage, or stage all changes."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Message": {
                    "type": "string",
                    "description": "Commit message.",
                },
                "Files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of files to stage. If empty, stages all.",
                },
                "Cwd": {
                    "type": "string",
                    "description": "Repository working directory.",
                },
            },
            "required": ["Message", "Cwd"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        message = arguments.get("Message", "")
        files = arguments.get("Files", [])
        cwd = arguments.get("Cwd", "")

        if not message:
            return StepResult.error_result("Commit message is required", StepType.GIT_COMMIT)
        if not cwd or not os.path.isdir(cwd):
            return StepResult.error_result(f"Invalid Cwd: {cwd}", StepType.GIT_COMMIT)

        try:
            if files:
                for f in files:
                    subprocess.run(["git", "add", f], cwd=cwd, capture_output=True, check=True)
            else:
                subprocess.run(["git", "add", "-A"], cwd=cwd, capture_output=True, check=True)

            result = subprocess.run(
                ["git", "commit", "-m", message],
                cwd=cwd,
                capture_output=True,
                text=True,
            )
            output = result.stdout + result.stderr
            return StepResult(
                output=f"Git commit result:\n{output}",
                success=result.returncode == 0,
                step_type=StepType.GIT_COMMIT,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Git commit failed: {e}", StepType.GIT_COMMIT)


class LintDiffTool(Tool):
    """Show git diff of recent changes."""

    def tool_name(self) -> str:
        return "lint_diff"

    def tool_description(self) -> str:
        return "Show the git diff of recent changes, useful for reviewing what has been modified."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Cwd": {
                    "type": "string",
                    "description": "Repository working directory.",
                },
                "FilePath": {
                    "type": "string",
                    "description": "Optional specific file to diff.",
                },
            },
            "required": ["Cwd"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        cwd = arguments.get("Cwd", "")
        filepath = arguments.get("FilePath", "")

        if not cwd or not os.path.isdir(cwd):
            return StepResult.error_result(f"Invalid Cwd: {cwd}", StepType.LINT_DIFF)

        try:
            cmd = ["git", "diff", "--stat"]
            if filepath:
                cmd.append(filepath)
            result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=10)

            cmd_full = ["git", "diff"]
            if filepath:
                cmd_full.append(filepath)
            result_full = subprocess.run(cmd_full, cwd=cwd, capture_output=True, text=True, timeout=10)

            diff = result_full.stdout
            if len(diff) > 3000:
                diff = diff[:3000] + f"\n...[{len(diff)-3000} chars truncated]"

            return StepResult(
                output=f"Git diff:\n{result.stdout}\n{diff}" if diff else "No changes detected.",
                step_type=StepType.LINT_DIFF,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Diff failed: {e}", StepType.LINT_DIFF)


TOOLS = [
    CompileTool(),
    GitCommitTool(),
    LintDiffTool(),
]
