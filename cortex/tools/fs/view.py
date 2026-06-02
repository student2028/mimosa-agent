"""
File viewing tools.
"""

from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.tools.fs.helpers import _read_file_cached, _check_path_allowed


class ViewFileTool(Tool):
    """
    View file contents with optional line range.
    """

    def tool_name(self) -> str:
        return "view_file"

    def tool_description(self) -> str:
        return (
            "View the contents of a file. The file lines are 1-indexed. "
            "Use StartLine and EndLine to view a specific range. "
            "You can view at most 500 lines at a time."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "AbsolutePath": {
                    "type": "string",
                    "description": "Absolute path to the file to view.",
                },
                "StartLine": {
                    "type": "integer",
                    "description": "Optional start line (1-indexed, inclusive).",
                },
                "EndLine": {
                    "type": "integer",
                    "description": "Optional end line (1-indexed, inclusive).",
                },
            },
            "required": ["AbsolutePath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        path = arguments.get("AbsolutePath") or arguments.get("path") or arguments.get("file_path") or arguments.get("FilePath") or ""
        
        if not path:
            for v in arguments.values():
                if isinstance(v, str) and (v.startswith("/") or v.startswith("\\") or ":" in v or "." in v):
                    path = v
                    break
                    
        if not path and len(arguments) == 1:
            val = list(arguments.values())[0]
            if isinstance(val, str):
                path = val

        start = arguments.get("StartLine")
        end = arguments.get("EndLine")

        if not path:
            return StepResult.error_result("AbsolutePath is required", StepType.VIEW_FILE)

        if not os.path.isabs(path):
            return StepResult.error_result(f"Path must be absolute: {path}", StepType.VIEW_FILE)

        if not os.path.exists(path):
            return StepResult.error_result(f"File not found: {path}", StepType.VIEW_FILE)

        if not os.path.isfile(path):
            return StepResult.error_result(f"Not a file: {path}", StepType.VIEW_FILE)

        blocked = _check_path_allowed(path, context, StepType.VIEW_FILE)
        if blocked is not None:
            return blocked

        try:
            content = _read_file_cached(path, context)
            lines = content.splitlines(keepends=True)
        except OSError as e:
            return StepResult.error_result(f"Failed to read {path}: {e}", StepType.VIEW_FILE)

        total_lines = len(lines)

        if start is not None or end is not None:
            s = max(1, start or 1) - 1
            e = min(total_lines, end or total_lines)
            selected = lines[s:e]
            header = f"File: {path} (lines {s+1}-{e} of {total_lines})\n"
        else:
            if total_lines > 500:
                selected = lines[:500]
                header = f"File: {path} (showing first 500 of {total_lines} lines)\n"
            else:
                selected = lines
                header = f"File: {path} ({total_lines} lines)\n"

        start_num = (start or 1) if start else 1
        numbered = []
        for i, line in enumerate(selected):
            numbered.append(f"{start_num + i:>6} | {line.rstrip()}")

        return StepResult(
            output=header + "\n".join(numbered),
            step_type=StepType.VIEW_FILE,
            metadata={"path": path, "total_lines": total_lines},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        return await asyncio.to_thread(self.execute, arguments, context)


class ViewFileOutlineTool(Tool):
    """Show file outline — top-level functions, classes, methods."""

    def tool_name(self) -> str:
        return "view_file_outline"

    def tool_description(self) -> str:
        return (
            "List the symbols (functions, classes, methods) defined in a file. "
            "Useful for understanding file structure without reading the whole file."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {
                    "type": "string",
                    "description": "Absolute path to the file.",
                },
            },
            "required": ["FilePath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        if not filepath or not os.path.isfile(filepath):
            return StepResult.error_result(f"File not found: {filepath}", StepType.VIEW_FILE_OUTLINE)

        blocked = _check_path_allowed(filepath, context, StepType.VIEW_FILE_OUTLINE)
        if blocked is not None:
            return blocked

        ext = os.path.splitext(filepath)[1].lower()

        try:
            with open(filepath, "r", errors="replace") as f:
                lines = f.readlines()

            symbols = []
            if ext in (".py",):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r"^(class |def |async def )", stripped):
                        indent = len(line) - len(line.lstrip())
                        prefix = "  " * (indent // 4)
                        symbols.append(f"  {i:>4} | {prefix}{stripped.split('(')[0].split(':')[0]}")
            elif ext in (".js", ".ts", ".jsx", ".tsx"):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r"^(export )?(function |class |const |let |var |async function )", stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            elif ext in (".go",):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r"^(func |type )", stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            elif ext in (".java", ".kt"):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(
                        r"^\s*(public |private |protected )?(static )?"
                        r"(class |interface |enum |void |int |String |def )",
                        stripped,
                    ):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            elif ext in (".rs",):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r"^(pub )?(fn |struct |enum |trait |impl |mod )", stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            else:
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r"^(def |class |function |func |fn |pub fn |export |module )", stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")

            if not symbols:
                return StepResult(
                    output=f"File outline of {filepath}: No symbols detected ({len(lines)} lines, {ext})",
                    step_type=StepType.VIEW_FILE_OUTLINE,
                )

            return StepResult(
                output=f"File outline of {filepath} ({len(lines)} lines):\n" + "\n".join(symbols),
                step_type=StepType.VIEW_FILE_OUTLINE,
                metadata={"file": filepath, "symbols": len(symbols)},
            )
        except OSError as e:
            return StepResult.error_result(f"Failed to read outline: {e}", StepType.VIEW_FILE_OUTLINE)


class ViewContentChunkTool(Tool):
    """Legacy alias for view_file with a required line range."""

    _view_file = ViewFileTool()

    def tool_name(self) -> str:
        return "view_content_chunk"

    def tool_description(self) -> str:
        return (
            "View a specific line range of a file. Prefer view_file when possible; "
            "this tool exists for compatibility with older prompts."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {"type": "string", "description": "Absolute path to the file."},
                "StartLine": {"type": "integer", "description": "Start line (1-indexed)."},
                "EndLine": {"type": "integer", "description": "End line (1-indexed, inclusive)."},
            },
            "required": ["FilePath", "StartLine", "EndLine"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        start = arguments.get("StartLine", 1)
        end = arguments.get("EndLine", start + 50)
        result = self._view_file.execute(
            {
                "AbsolutePath": arguments.get("FilePath", ""),
                "StartLine": start,
                "EndLine": end,
            },
            context,
        )
        return StepResult(
            output=result.output,
            success=result.success,
            step_type=StepType.VIEW_CONTENT_CHUNK,
            metadata=result.metadata,
            error=result.error,
        )
