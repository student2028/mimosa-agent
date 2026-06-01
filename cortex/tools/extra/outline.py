"""File outline and content chunk viewing tools."""

from __future__ import annotations

import os
import re
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

# 1. View File Outline
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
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

        ext = os.path.splitext(filepath)[1].lower()

        try:
            with open(filepath, "r", errors="replace") as f:
                lines = f.readlines()

            symbols = []
            if ext in (".py",):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(class |def |async def )', stripped):
                        indent = len(line) - len(line.lstrip())
                        prefix = "  " * (indent // 4)
                        symbols.append(f"  {i:>4} | {prefix}{stripped.split('(')[0].split(':')[0]}")
            elif ext in (".js", ".ts", ".jsx", ".tsx"):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(export )?(function |class |const |let |var |async function )', stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            elif ext in (".go",):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(func |type )', stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            elif ext in (".java", ".kt"):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^\s*(public |private |protected )?(static )?(class |interface |enum |void |int |String |def )', stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            elif ext in (".rs",):
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(pub )?(fn |struct |enum |trait |impl |mod )', stripped):
                        symbols.append(f"  {i:>4} | {stripped[:80]}")
            else:
                # Generic: look for function-like patterns
                for i, line in enumerate(lines, 1):
                    stripped = line.rstrip()
                    if re.match(r'^(def |class |function |func |fn |pub fn |export |module )', stripped):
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


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 2. View Content Chunk
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ViewContentChunkTool(Tool):
    """View a specific chunk of a large file."""

    def tool_name(self) -> str:
        return "view_content_chunk"

    def tool_description(self) -> str:
        return (
            "View a specific line range of a file. Use this when a file is too large "
            "to view entirely, or when you need to focus on a specific section."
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
        filepath = arguments.get("FilePath", "")
        start = arguments.get("StartLine", 1)
        end = arguments.get("EndLine", start + 50)

        if not filepath or not os.path.isfile(filepath):
            return StepResult.error_result(f"File not found: {filepath}", StepType.VIEW_CONTENT_CHUNK)

        try:
            with open(filepath, "r", errors="replace") as f:
                lines = f.readlines()

            total = len(lines)
            start = max(1, min(start, total))
            end = max(start, min(end, total))

            chunk = []
            for i in range(start - 1, end):
                chunk.append(f"{i + 1:>6} | {lines[i].rstrip()}")

            return StepResult(
                output=f"File: {filepath} (lines {start}-{end} of {total}):\n" + "\n".join(chunk),
                step_type=StepType.VIEW_CONTENT_CHUNK,
                metadata={"file": filepath, "start": start, "end": end, "total": total},
            )
        except OSError as e:
            return StepResult.error_result(f"Failed to read chunk: {e}", StepType.VIEW_CONTENT_CHUNK)

