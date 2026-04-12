"""
Cortex Bridge Protocol
Defines JSON-RPC schemas for Cortex Agent <-> IDE communication.
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class BridgeMethod(str, Enum):
    # Cortex -> IDE (Requests)
    GET_VISIBLE_EDITORS = "GetVisibleEditors"
    GET_DIAGNOSTICS = "GetDiagnostics"
    OPEN_EDITOR = "OpenEditor"
    # IDE -> Cortex (Events)
    CURSOR_MOVED = "CursorMoved"


@dataclass
class Position:
    line: int
    character: int

@dataclass
class Range:
    start: Position
    end: Position

@dataclass
class Diagnostic:
    severity: str  # error, warning, info
    message: str
    range: Range

@dataclass
class EditorState:
    file_path: str
    visible_ranges: List[Range]
    cursor_position: Position
    content_snippet: str = ""
    diagnostics: List[Diagnostic] = field(default_factory=list)

