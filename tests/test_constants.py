"""
Tests for cortex/constants.py — Centralized constants.
"""

from cortex.config.constants import SSEEvent, BuiltinTool, AgentMode


class TestSSEEvent:
    """Tests for SSE event type constants."""

    def test_all_events_are_strings(self):
        for attr in ("CASCADE_ID", "TEXT", "TOOL_CALL", "FINAL", "ERROR", "DONE"):
            val = getattr(SSEEvent, attr)
            assert isinstance(val, str)
            assert len(val) > 0

    def test_event_values(self):
        assert SSEEvent.CASCADE_ID == "cascade_id"
        assert SSEEvent.TEXT == "text"
        assert SSEEvent.TOOL_CALL == "tool_call"
        assert SSEEvent.FINAL == "final"
        assert SSEEvent.ERROR == "error"
        assert SSEEvent.DONE == "done"

    def test_no_duplicate_values(self):
        values = [SSEEvent.CASCADE_ID, SSEEvent.TEXT, SSEEvent.TOOL_CALL,
                  SSEEvent.FINAL, SSEEvent.ERROR, SSEEvent.DONE]
        assert len(values) == len(set(values))


class TestBuiltinTool:
    """Tests for built-in tool name constants."""

    def test_core_tools(self):
        assert BuiltinTool.FINISH == "finish"
        assert BuiltinTool.INFORM == "inform"
        assert BuiltinTool.ASK_USER_QUESTION == "ask_user_question"

    def test_memory_tools(self):
        assert BuiltinTool.CORE_MEMORY_APPEND == "core_memory_append"
        assert BuiltinTool.CORE_MEMORY_REPLACE == "core_memory_replace"
        assert BuiltinTool.ARCHIVAL_MEMORY_INSERT == "archival_memory_insert"
        assert BuiltinTool.ARCHIVAL_MEMORY_SEARCH == "archival_memory_search"


class TestAgentMode:
    """Tests for agent mode constants."""

    def test_mode_values(self):
        assert AgentMode.CODE == "code"
        assert AgentMode.CHAT == "chat"
        assert AgentMode.ARENA == "arena"
