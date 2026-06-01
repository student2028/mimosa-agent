"""Constants shared across the Mimosa codebase.

Centralises magic strings that were previously scattered across multiple
modules, making them easier to grep, rename, and validate.
"""

from __future__ import annotations


# ── SSE Event Types (server → frontend) ──────────────────────────────

class SSEEvent:
    """Server-Sent Event type constants used in SSE streaming."""
    CASCADE_ID = "cascade_id"
    TEXT = "text"
    TOOL_CALL = "tool_call"
    FINAL = "final"
    ERROR = "error"
    DONE = "done"
    TOKEN_USAGE = "token_usage"  # Real-time token consumption data


# ── Built-in Tool Names ─────────────────────────────────────────────

class BuiltinTool:
    """Well-known tool names referenced across engine, registry, and prompt."""
    FINISH = "finish"
    INFORM = "inform"
    ASK_USER_QUESTION = "ask_user_question"
    SUGGESTIONS = "suggestions"
    UPDATE_PLAN = "update_plan"
    TODO_LIST = "todo_list"
    TODO_WRITE = "todo_write"
    CORE_MEMORY_APPEND = "core_memory_append"
    CORE_MEMORY_REPLACE = "core_memory_replace"
    ARCHIVAL_MEMORY_INSERT = "archival_memory_insert"
    ARCHIVAL_MEMORY_SEARCH = "archival_memory_search"
    COMPUTER_USE = "computer"

# ── Agent Turn Modes ────────────────────────────────────────────────

class AgentMode:
    """Agent execution modes."""
    CODE = "code"
    CHAT = "chat"
    ARENA = "arena"
