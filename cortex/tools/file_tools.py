"""
File operation tools.

Implements the file tools found in the core engine:
  - ViewFileTool (ViewFileStringConverter)
  - WriteToFileTool (CortexStepWriteToFile)
  - ListDirectoryTool (ListDirStringConverter)
  - FindTool (CortexStepFind)
  - ReplaceFileContentTool (ProposeCodeStringConverter / replace_file_content)
"""

from __future__ import annotations

import asyncio
import difflib
import fnmatch
import logging
import os
import re
from typing import Any

logger = logging.getLogger(__name__)


# ── Claude Code FileEditTool-inspired normalization helpers ──

def _normalize_quotes(s: str) -> str:
    """Convert curly/smart quotes to straight quotes for matching."""
    return (
        s.replace("\u2018", "'").replace("\u2019", "'")
         .replace("\u201c", '"').replace("\u201d", '"')
    )


def _find_actual_string(file_content: str, search_string: str) -> str | None:
    """Find the actual string in file content, accounting for quote normalization."""
    if search_string in file_content:
        return search_string
    normalized_search = _normalize_quotes(search_string)
    normalized_file = _normalize_quotes(file_content)
    idx = normalized_file.find(normalized_search)
    if idx != -1:
        return file_content[idx:idx + len(search_string)]
    return None


def _strip_trailing_whitespace(s: str) -> str:
    """Strip trailing whitespace from each line (preserving line endings)."""
    return re.sub(r'[ \t]+$', '', s, flags=re.MULTILINE)


def _generate_diff_snippet(original: str, new: str, path: str, context: int = 3) -> str:
    """Generate a unified diff snippet showing what changed."""
    orig_lines = original.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    diff = difflib.unified_diff(
        orig_lines, new_lines,
        fromfile=f"a/{os.path.basename(path)}",
        tofile=f"b/{os.path.basename(path)}",
        n=context,
    )
    result = ''.join(diff)
    if len(result) > 2000:
        result = result[:2000] + '\n... [diff truncated]'
    return result

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool


def _read_file_cached(path: str, context: ExecutionContext) -> str:
    """Read a file with ExecutionContext caching."""
    stat = os.stat(path)
    mtime = stat.st_mtime
    if hasattr(context, "file_read_cache"):
        cached = context.file_read_cache.get(path)
        if cached and cached[0] == mtime:
            return cached[1]
    
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()
        
    if hasattr(context, "file_read_cache"):
        context.file_read_cache[path] = (mtime, content)
    return content


def _invalidate_file_cache(path: str, context: ExecutionContext) -> None:
    """Invalidate file cache upon writing."""
    if hasattr(context, "file_read_cache"):
        context.file_read_cache.pop(path, None)


def _check_path_allowed(path: str, context: ExecutionContext, step_type: StepType) -> StepResult | None:
    if context.is_path_allowed(path):
        return None
    return StepResult.error_result(
        f"Path '{path}' is outside allowed workspace paths.",
        step_type,
    )


class ViewFileTool(Tool):
    """
    View file contents with optional line range.

    Implements the core component.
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
            # Fallback to the first value that looks like a file path
            for v in arguments.values():
                if isinstance(v, str) and (v.startswith("/") or v.startswith("\\") or ":" in v or "." in v):
                    path = v
                    break
                    
        # Ultimate fallback: if there's only one string argument provided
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

        # Apply line range
        if start is not None or end is not None:
            s = max(1, start or 1) - 1  # convert to 0-indexed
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

        # Add line numbers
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


class WriteToFileTool(Tool):
    """
    Create a new file or overwrite an existing one.

    Implements the core component.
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


class ListDirectoryTool(Tool):
    """
    List directory contents.

    Implements the core component.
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

    Implements the core component.
    Uses Python's os.walk + fnmatch as a fallback for fd/find.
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


class ReplaceFileContentTool(Tool):
    """
    Replace content in a file.

    Implements ProposeCodeStringConverter / replace_file_content in the core engine.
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

        # ── Strip trailing whitespace from replacement (Claude Code pattern) ──
        if not path.endswith(('.md', '.mdx')):
            replacement = _strip_trailing_whitespace(replacement)

        # ── Try exact match first, then quote-normalized match ──
        actual_target = _find_actual_string(content, target)
        if actual_target is not None:
            # Found via exact or quote-normalized match
            target = actual_target  # Use the actual string from the file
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
            # ── Fuzzy fallback (Claude Code FileEditTool-inspired) ──
            # When exact match fails, try to find the closest matching block
            # using SequenceMatcher. This handles minor whitespace differences,
            # trailing newlines, or small typos from the LLM.
            import difflib

            target_lines = target.splitlines(keepends=True)
            content_lines = content.splitlines(keepends=True)

            # Defensive: reject empty or whitespace-only targets
            if not target.strip() or not target_lines:
                return StepResult.error_result(
                    f"Target content is empty or whitespace-only.",
                    StepType.CODE_ACTION,
                )

            # Skip fuzzy for very large files (CPU protection)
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
            # Raise threshold for short targets to prevent false positives
            threshold = 0.92 if target_len <= 3 else 0.85

            # Sliding window search for best fuzzy match
            for i in range(len(content_lines) - target_len + 1):
                candidate = content_lines[i : i + target_len]
                ratio = difflib.SequenceMatcher(
                    None, target_lines, candidate
                ).ratio()
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_start = i
                    best_end = i + target_len

            # Threshold: dynamically higher for short targets
            if best_ratio < threshold:
                return StepResult.error_result(
                    f"Target content not found in {path} (best fuzzy match: {best_ratio:.0%}). "
                    f"Ensure the target matches the file content. Use view_file to check the current content.",
                    StepType.CODE_ACTION,
                )

            # Replace the fuzzy-matched block
            matched_text = "".join(content_lines[best_start:best_end])
            new_content = content.replace(matched_text, replacement, 1)

            # ── Reversible edit: auto-backup before fuzzy write ──
            # Only on fuzzy path where mis-replacement risk is higher.
            # Gated by env var, off by default to avoid noise.
            if os.environ.get("CORTEX_FILE_REPLACE_BACKUP", "").lower() in ("1", "true", "yes"):
                file_size = os.path.getsize(path)
                if file_size < 1_048_576:  # Skip backup for files > 1MB
                    import shutil
                    backup_dir = os.path.join(os.path.dirname(path), ".cortex_backups")
                    os.makedirs(backup_dir, exist_ok=True)
                    backup_path = os.path.join(backup_dir, os.path.basename(path) + ".bak")
                    shutil.copy2(path, backup_path)

            import logging
            logging.getLogger(__name__).info(
                "Fuzzy match applied in %s (%.0f%% similarity, lines %d-%d)",
                path, best_ratio * 100, best_start + 1, best_end,
            )

        # ── Sanity check: did anything actually change? ──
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

        # ── Generate diff snippet for user visibility ──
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


def _format_size(size: int) -> str:
    """Format file size in human-readable form."""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.1f}{unit}" if unit != "B" else f"{size}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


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


TOOLS = [
    ViewFileTool(),
    WriteToFileTool(),
    ListDirectoryTool(),
    FindTool(),
    ReplaceFileContentTool(),
    ViewFileOutlineTool(),
    ViewContentChunkTool(),
]
