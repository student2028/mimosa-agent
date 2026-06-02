"""
File tool helpers for reading, caching, diff generation, etc.
"""

import difflib
import os
import re
from cortex.tools.base import ExecutionContext, StepResult, StepType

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

def _format_size(size: int) -> str:
    """Format file size in human-readable form."""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.1f}{unit}" if unit != "B" else f"{size}{unit}"
        size /= 1024
    return f"{size:.1f}TB"
