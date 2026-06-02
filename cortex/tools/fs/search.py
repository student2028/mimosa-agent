"""
File search tools (list directories, find files).
"""

from __future__ import annotations

import asyncio
import fnmatch
import os
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.tools.fs.helpers import _check_path_allowed, _format_size


class ListDirectoryTool(Tool):
    """
    List directory contents.
    """

    def tool_name(self) -> str:
        return "list_directory"

    def tool_description(self) -> str:
        return (
            "List the contents of a directory. Shows files and subdirectories "
            "with their types and sizes."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "DirectoryPath": {
                    "type": "string",
                    "description": "Absolute path to the directory to list.",
                },
                "MaxDepth": {
                    "type": "integer",
                    "description": "Maximum depth to recurse (default 1).",
                    "default": 1,
                },
            },
            "required": ["DirectoryPath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        dir_path = arguments.get("DirectoryPath", "")
        max_depth = arguments.get("MaxDepth", 1)

        if not dir_path:
            return StepResult.error_result("DirectoryPath is required", StepType.LIST_DIRECTORY)

        if not os.path.isabs(dir_path):
            return StepResult.error_result(f"Path must be absolute: {dir_path}", StepType.LIST_DIRECTORY)

        if not os.path.exists(dir_path):
            return StepResult.error_result(f"Directory not found: {dir_path}", StepType.LIST_DIRECTORY)

        if not os.path.isdir(dir_path):
            return StepResult.error_result(f"Not a directory: {dir_path}", StepType.LIST_DIRECTORY)

        blocked = _check_path_allowed(dir_path, context, StepType.LIST_DIRECTORY)
        if blocked is not None:
            return blocked

        entries = []
        max_depth = max(1, int(max_depth))
        try:
            for root, dirs, files in os.walk(dir_path):
                depth = 0 if root == dir_path else len(os.path.relpath(root, dir_path).split(os.sep))
                if depth >= max_depth:
                    dirs.clear()
                indent = "  " * depth
                if root != dir_path:
                    entries.append(f"{indent}📁 {os.path.basename(root)}/")
                for name in sorted(files):
                    full_path = os.path.join(root, name)
                    try:
                        size_str = _format_size(os.path.getsize(full_path))
                    except OSError:
                        size_str = "?"
                    rel_name = name if root == dir_path else os.path.join(os.path.relpath(root, dir_path), name)
                    entries.append(f"{indent}  📄 {rel_name} ({size_str})")
        except PermissionError:
            return StepResult.error_result(f"Permission denied: {dir_path}", StepType.LIST_DIRECTORY)

        header = f"Directory: {dir_path} (max depth {max_depth}, {len(entries)} entries)\n"
        return StepResult(
            output=header + "\n".join(entries) if entries else header + "  (empty)",
            step_type=StepType.LIST_DIRECTORY,
            metadata={"path": dir_path, "count": len(entries), "max_depth": max_depth},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        return await asyncio.to_thread(self.execute, arguments, context)


class FindTool(Tool):
    """
    Find files by name pattern.
    """

    def tool_name(self) -> str:
        return "find"

    def tool_description(self) -> str:
        return (
            "Search for files and directories by name pattern within a directory. "
            "Pattern supports glob format (e.g., '*.py', 'test_*')."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "SearchDirectory": {
                    "type": "string",
                    "description": "Absolute path to the directory to search in.",
                },
                "Pattern": {
                    "type": "string",
                    "description": "Glob pattern to match file names.",
                },
                "Type": {
                    "type": "string",
                    "enum": ["file", "directory", "any"],
                    "description": "Type filter.",
                    "default": "any",
                },
                "MaxDepth": {
                    "type": "integer",
                    "description": "Maximum search depth.",
                    "default": 10,
                },
            },
            "required": ["SearchDirectory", "Pattern"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        search_dir = arguments.get("SearchDirectory", "")
        pattern = arguments.get("Pattern", "*")
        type_filter = arguments.get("Type", "any")
        max_depth = arguments.get("MaxDepth", 10)

        if not search_dir or not os.path.isdir(search_dir):
            return StepResult.error_result(
                f"SearchDirectory not found or not a directory: {search_dir}",
                StepType.FIND,
            )

        blocked = _check_path_allowed(search_dir, context, StepType.FIND)
        if blocked is not None:
            return blocked

        results = []
        max_results = 50

        for root, dirs, files in os.walk(search_dir):
            depth = root.replace(search_dir, "").count(os.sep)
            if depth >= max_depth:
                dirs.clear()
                continue

            if type_filter in ("directory", "any"):
                for d in dirs:
                    if fnmatch.fnmatch(d, pattern):
                        rel = os.path.relpath(os.path.join(root, d), search_dir)
                        results.append(f"  📁 {rel}/")
                        if len(results) >= max_results:
                            break

            if type_filter in ("file", "any"):
                for f in files:
                    if fnmatch.fnmatch(f, pattern):
                        full = os.path.join(root, f)
                        rel = os.path.relpath(full, search_dir)
                        try:
                            size_str = _format_size(os.path.getsize(full))
                        except OSError:
                            size_str = "?"
                        results.append(f"  📄 {rel} ({size_str})")
                        if len(results) >= max_results:
                            break

            if len(results) >= max_results:
                break

        header = f"Find '{pattern}' in {search_dir}: {len(results)} results"
        if len(results) >= max_results:
            header += f" (capped at {max_results})"
        header += "\n"

        return StepResult(
            output=header + "\n".join(results) if results else header + "  No matches found.",
            step_type=StepType.FIND,
            metadata={"pattern": pattern, "count": len(results)},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        return await asyncio.to_thread(self.execute, arguments, context)
