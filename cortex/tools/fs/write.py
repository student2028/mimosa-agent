"""
File writing tools.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.tools.fs.helpers import (
    _check_path_allowed,
    _find_actual_string,
    _generate_diff_snippet,
    _invalidate_file_cache,
    _read_file_cached,
    _strip_trailing_whitespace,
)

logger = logging.getLogger(__name__)


class WriteToFileTool(Tool):
    """
    Create a new file or overwrite an existing one.
    """

    def tool_name(self) -> str:
        return "write_to_file"

    def tool_description(self) -> str:
        return (
            "Create a new file with the specified content. Parent directories will be "
            "created automatically. Set Overwrite to true to overwrite existing files."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "TargetFile": {
                    "type": "string",
                    "description": "Absolute path to the file to create.",
                },
                "CodeContent": {
                    "type": "string",
                    "description": "The content to write to the file.",
                },
                "Overwrite": {
                    "type": "boolean",
                    "description": "Set to true to overwrite existing files.",
                    "default": False,
                },
            },
            "required": ["TargetFile", "CodeContent"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        path = arguments.get("TargetFile", "")
        content = arguments.get("CodeContent", "")
        overwrite = arguments.get("Overwrite", False)

        if not path:
            return StepResult.error_result("TargetFile is required", StepType.WRITE_TO_FILE)

        if not os.path.isabs(path):
            return StepResult.error_result(f"Path must be absolute: {path}", StepType.WRITE_TO_FILE)

        if os.path.exists(path) and not overwrite:
            return StepResult.error_result(
                f"File already exists: {path}. Set Overwrite to true to overwrite.",
                StepType.WRITE_TO_FILE,
            )

        blocked = _check_path_allowed(path, context, StepType.WRITE_TO_FILE)
        if blocked is not None:
            return blocked

        try:
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            _invalidate_file_cache(path, context)
        except OSError as e:
            return StepResult.error_result(f"Failed to write {path}: {e}", StepType.WRITE_TO_FILE)

        line_count = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
        return StepResult(
            output=f"Successfully wrote {line_count} lines to {path}",
            step_type=StepType.WRITE_TO_FILE,
            metadata={"path": path, "lines": line_count, "bytes": len(content.encode("utf-8"))},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        return await asyncio.to_thread(self.execute, arguments, context)


class ReplaceFileContentTool(Tool):
    """
    Replace content in a file.
    """

    def tool_name(self) -> str:
        return "replace_file_content"

    def tool_description(self) -> str:
        return (
            "Replace specific content in a file. Performs exact string replacement. "
            "When editing text from view_file output, preserve exact indentation. "
            "The edit will FAIL if TargetContent is not found or not unique — "
            "add more surrounding context to make it unique, or set ReplaceAll=true "
            "to replace every occurrence (useful for renaming variables)."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "TargetFile": {
                    "type": "string",
                    "description": "Absolute path to the file to modify.",
                },
                "TargetContent": {
                    "type": "string",
                    "description": "Exact string to find and replace.",
                },
                "ReplacementContent": {
                    "type": "string",
                    "description": "The replacement content.",
                },
                "ReplaceAll": {
                    "type": "boolean",
                    "description": "If true, replace ALL occurrences of TargetContent. Useful for renaming variables/functions.",
                    "default": False,
                },
            },
            "required": ["TargetFile", "TargetContent", "ReplacementContent"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        path = arguments.get("TargetFile", "")
        target = arguments.get("TargetContent", "")
        replacement = arguments.get("ReplacementContent", "")
        replace_all = arguments.get("ReplaceAll", False)

        if not path:
            return StepResult.error_result(
                "TargetFile is a required parameter.",
                StepType.CODE_ACTION,
            )

        if not os.path.exists(path):
            return StepResult.error_result(f"File not found: {path}", StepType.CODE_ACTION)

        blocked = _check_path_allowed(path, context, StepType.CODE_ACTION)
        if blocked is not None:
            return blocked

        try:
            content = _read_file_cached(path, context)
        except OSError as e:
            return StepResult.error_result(f"Failed to read {path}: {e}", StepType.CODE_ACTION)

        if not path.endswith(('.md', '.mdx')):
            replacement = _strip_trailing_whitespace(replacement)

        actual_target = _find_actual_string(content, target)
        if actual_target is not None:
            target = actual_target
            count = content.count(target)
            if replace_all:
                new_content = content.replace(target, replacement)
                logger.info("replace_all: replaced %d occurrences in %s", count, path)
            elif count > 1:
                return StepResult.error_result(
                    f"Target content found {count} times in {path}. "
                    "Set ReplaceAll=true to replace all, or add more context to make it unique.",
                    StepType.CODE_ACTION,
                )
            else:
                new_content = content.replace(target, replacement, 1)
        else:
            import difflib

            target_lines = target.splitlines(keepends=True)
            content_lines = content.splitlines(keepends=True)

            if not target.strip() or not target_lines:
                return StepResult.error_result(
                    f"Target content is empty or whitespace-only.",
                    StepType.CODE_ACTION,
                )

            if len(content_lines) > 10_000:
                return StepResult.error_result(
                    f"Target content not found in {path} (file has {len(content_lines)} lines, "
                    f"too large for fuzzy matching). Ensure the target matches exactly.",
                    StepType.CODE_ACTION,
                )

            best_ratio = 0.0
            best_start = -1
            best_end = -1
            target_len = len(target_lines)
            threshold = 0.92 if target_len <= 3 else 0.85

            for i in range(len(content_lines) - target_len + 1):
                candidate = content_lines[i : i + target_len]
                ratio = difflib.SequenceMatcher(
                    None, target_lines, candidate
                ).ratio()
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_start = i
                    best_end = i + target_len

            if best_ratio < threshold:
                return StepResult.error_result(
                    f"Target content not found in {path} (best fuzzy match: {best_ratio:.0%}). "
                    f"Ensure the target matches the file content. Use view_file to check the current content.",
                    StepType.CODE_ACTION,
                )

            matched_text = "".join(content_lines[best_start:best_end])
            new_content = content.replace(matched_text, replacement, 1)

            if os.environ.get("CORTEX_FILE_REPLACE_BACKUP", "").lower() in ("1", "true", "yes"):
                file_size = os.path.getsize(path)
                if file_size < 1_048_576:
                    import shutil
                    backup_dir = os.path.join(os.path.dirname(path), ".cortex_backups")
                    os.makedirs(backup_dir, exist_ok=True)
                    backup_path = os.path.join(backup_dir, os.path.basename(path) + ".bak")
                    shutil.copy2(path, backup_path)

            logger.info(
                "Fuzzy match applied in %s (%.0f%% similarity, lines %d-%d)",
                path, best_ratio * 100, best_start + 1, best_end,
            )

        if new_content == content:
            return StepResult.error_result(
                f"Edit produced no changes in {path}. The replacement content is identical to the target.",
                StepType.CODE_ACTION,
            )

        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(new_content)
            _invalidate_file_cache(path, context)
        except OSError as e:
            return StepResult.error_result(f"Failed to write {path}: {e}", StepType.CODE_ACTION)

        diff_snippet = _generate_diff_snippet(content, new_content, path)
        output_parts = [f"Successfully replaced content in {path}"]
        if diff_snippet:
            output_parts.append(f"\n```diff\n{diff_snippet}\n```")

        return StepResult(
            output="\n".join(output_parts),
            step_type=StepType.CODE_ACTION,
            metadata={"path": path, "has_diff": bool(diff_snippet)},
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        return await asyncio.to_thread(self.execute, arguments, context)
