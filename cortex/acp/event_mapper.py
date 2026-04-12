"""
Event mapper — translates Cortex SSE events into ACP session update notifications.
Ported from moltbot's event-mapper.ts (tool kind inference, tool title formatting,
tool location extraction, content extraction).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# ── Tool kind inference (moltbot event-mapper.ts: inferToolKind) ──

TOOL_KIND_MAP = {
    "read": "read",
    "write": "edit",
    "edit": "edit",
    "delete": "delete",
    "remove": "delete",
    "move": "move",
    "rename": "move",
    "search": "search",
    "find": "search",
    "grep": "search",
    "exec": "execute",
    "run": "execute",
    "bash": "execute",
    "command": "execute",
    "fetch": "fetch",
    "http": "fetch",
    "url": "fetch",
}


def infer_tool_kind(name: Optional[str]) -> str:
    if not name:
        return "other"
    normalized = name.lower()
    for keyword, kind in TOOL_KIND_MAP.items():
        if keyword in normalized:
            return kind
    return "other"


# ── Tool title formatting (moltbot event-mapper.ts: formatToolTitle) ──

def format_tool_title(name: Optional[str], args: Optional[Dict[str, Any]] = None) -> str:
    base = name or "tool"
    if not args:
        return base
    parts = []
    for key, value in args.items():
        raw = str(value) if not isinstance(value, str) else value
        safe = raw[:100] + "..." if len(raw) > 100 else raw
        parts.append(f"{key}: {safe}")
    return f"{base}: {', '.join(parts)}"


# ── Tool location extraction (moltbot event-mapper.ts: extractToolCallLocations) ──

TOOL_LOCATION_PATH_KEYS = [
    "path", "filePath", "file_path", "targetPath", "target_path",
    "targetFile", "target_file", "sourcePath", "source_path",
    "destinationPath", "destination_path", "oldPath", "old_path",
    "newPath", "new_path", "outputPath", "output_path",
    "inputPath", "input_path",
]

TOOL_LOCATION_LINE_KEYS = [
    "line", "lineNumber", "line_number", "startLine", "start_line",
]

TOOL_RESULT_PATH_MARKER_RE = re.compile(r"^(?:FILE|MEDIA):(.+)$", re.MULTILINE)
TOOL_LOCATION_MAX_DEPTH = 4
TOOL_LOCATION_MAX_NODES = 100


def extract_tool_locations(*values: Any) -> Optional[List[Dict[str, Any]]]:
    locations: Dict[str, Dict[str, Any]] = {}
    state = {"visited": 0}
    for value in values:
        _collect_tool_locations(value, locations, state, 0)
    return list(locations.values()) if locations else None


def _collect_tool_locations(
    value: Any,
    locations: Dict[str, Dict[str, Any]],
    state: Dict[str, int],
    depth: int,
):
    if state["visited"] >= TOOL_LOCATION_MAX_NODES or depth > TOOL_LOCATION_MAX_DEPTH:
        return
    state["visited"] += 1

    if isinstance(value, str):
        for match in TOOL_RESULT_PATH_MARKER_RE.finditer(value):
            candidate = match.group(1).strip()
            if candidate:
                _add_tool_location(locations, candidate)
        return

    if isinstance(value, list):
        for item in value:
            _collect_tool_locations(item, locations, state, depth + 1)
            if state["visited"] >= TOOL_LOCATION_MAX_NODES:
                return
        return

    if not isinstance(value, dict):
        return

    line = _extract_tool_location_line(value)
    for key in TOOL_LOCATION_PATH_KEYS:
        raw_path = value.get(key)
        if isinstance(raw_path, str):
            _add_tool_location(locations, raw_path, line)

    for key, nested in value.items():
        if key == "content":
            continue  # moltbot skips 'content' here; it's handled separately above
        _collect_tool_locations(nested, locations, state, depth + 1)
        if state["visited"] >= TOOL_LOCATION_MAX_NODES:
            return


def _extract_tool_location_line(record: Dict[str, Any]) -> Optional[int]:
    for key in TOOL_LOCATION_LINE_KEYS:
        val = record.get(key)
        if isinstance(val, (int, float)) and val > 0:
            return int(val)
    return None


def _add_tool_location(
    locations: Dict[str, Dict[str, Any]],
    raw_path: str,
    line: Optional[int] = None,
):
    path = raw_path.strip()
    if not path or len(path) > 4096 or "\0" in path:
        return
    if path.startswith(("http://", "https://")):
        return
    key = f"{path}:{line or ''}"
    if key not in locations:
        loc: Dict[str, Any] = {"path": path}
        if line:
            loc["line"] = line
        locations[key] = loc


# ── Content extraction from tool results ──

def extract_tool_content(value: Any) -> Optional[str]:
    """Extract displayable text from a tool result payload."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        # Try .content array first
        content = value.get("content")
        if isinstance(content, list):
            texts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    t = block.get("text", "")
                    if t.strip():
                        texts.append(t)
            if texts:
                return "\n".join(texts)
        # Fallback keys
        for key in ("text", "message", "error", "output"):
            fallback = value.get(key)
            if isinstance(fallback, str) and fallback.strip():
                return fallback
    return None


# ── Cortex SSE delta parsing ──

def parse_cortex_sse_delta(data: Dict[str, Any]) -> Tuple[str, Any]:
    """
    Parse a Cortex SSE event dict and return (event_type, event_data).
    
    Cortex SSE format (from _format_sse_event in server.py):
      {"cascade_id": ..., "choices": [{"delta": {"content": ...}}]}
      {"cascade_id": ..., "choices": [{"delta": {"tool_call": {...}}}]}
      {"cascade_id": ..., "choices": [{"delta": {"replace_content": ...}}]}
      {"cascade_id": ..., "choices": [{"delta": {"thought": ...}}]}
    """
    cascade_id = data.get("cascade_id")
    choices = data.get("choices", [])
    if not choices:
        return "unknown", data

    delta = choices[0].get("delta", {})

    # Order of priority: tool_call > replace_content > thought > content
    if "tool_call" in delta:
        return "tool_call", delta["tool_call"]
    if "replace_content" in delta:
        return "replace_content", delta["replace_content"]
    if "thought" in delta:
        return "thought", delta["thought"]
    if "content" in delta:
        return "content", delta["content"]

    # cascade_id announcement (first event)
    if cascade_id and not delta:
        return "cascade_id", cascade_id

    return "unknown", data
