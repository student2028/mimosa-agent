"""
Tests for cortex/llm/message.py — ChatMessage, ToolCall, FunctionCall, Role.
"""

import json
import pytest

from cortex.llm.message import Role, FunctionCall, ToolCall, ChatMessage


class TestRole:
    def test_values(self):
        assert Role.SYSTEM.value == "system"
        assert Role.USER.value == "user"
        assert Role.ASSISTANT.value == "assistant"
        assert Role.TOOL.value == "tool"

    def test_from_string(self):
        assert Role("system") == Role.SYSTEM
        assert Role("user") == Role.USER


class TestFunctionCall:
    def test_create(self):
        fc = FunctionCall(name="test", arguments='{"key": "value"}')
        assert fc.name == "test"
        assert fc.arguments == '{"key": "value"}'

    def test_parsed_arguments(self):
        fc = FunctionCall(name="test", arguments='{"a": 1, "b": 2}')
        parsed = fc.parsed_arguments()
        assert parsed == {"a": 1, "b": 2}

    def test_parsed_arguments_empty(self):
        fc = FunctionCall(name="test", arguments="{}")
        assert fc.parsed_arguments() == {}

    def test_to_dict(self):
        fc = FunctionCall(name="run", arguments='{"cmd": "ls"}')
        d = fc.to_dict()
        assert d == {"name": "run", "arguments": '{"cmd": "ls"}'}

    def test_from_dict(self):
        fc = FunctionCall.from_dict({"name": "exec", "arguments": '{"x": 1}'})
        assert fc.name == "exec"
        assert fc.arguments == '{"x": 1}'

    def test_from_dict_missing_arguments(self):
        fc = FunctionCall.from_dict({"name": "test"})
        assert fc.arguments == "{}"


class TestToolCall:
    def test_create_with_dict(self):
        tc = ToolCall.create("view_file", {"path": "/tmp/test.py"})
        assert tc.function.name == "view_file"
        assert tc.type == "function"
        assert tc.id.startswith("call_")
        parsed = tc.function.parsed_arguments()
        assert parsed["path"] == "/tmp/test.py"

    def test_create_with_string(self):
        tc = ToolCall.create("test", '{"a": 1}')
        assert tc.function.arguments == '{"a": 1}'

    def test_to_dict(self):
        tc = ToolCall.create("run", {"cmd": "ls"})
        d = tc.to_dict()
        assert d["type"] == "function"
        assert d["function"]["name"] == "run"
        assert "id" in d

    def test_from_dict(self):
        data = {
            "id": "call_abc123",
            "type": "function",
            "function": {"name": "test", "arguments": "{}"},
        }
        tc = ToolCall.from_dict(data)
        assert tc.id == "call_abc123"
        assert tc.function.name == "test"

    def test_roundtrip(self):
        original = ToolCall.create("view_file", {"AbsolutePath": "/tmp/x.py"})
        d = original.to_dict()
        restored = ToolCall.from_dict(d)
        assert restored.id == original.id
        assert restored.function.name == original.function.name
        assert restored.function.arguments == original.function.arguments


class TestChatMessage:
    def test_system_message(self):
        m = ChatMessage.system("You are a helpful assistant.")
        assert m.role == Role.SYSTEM
        assert m.content == "You are a helpful assistant."

    def test_user_message(self):
        m = ChatMessage.user("Hello!")
        assert m.role == Role.USER
        assert m.content == "Hello!"

    def test_user_multimodal(self):
        parts = [{"type": "text", "text": "What is this?"}, {"type": "image_url", "image_url": {"url": "..."}}]
        m = ChatMessage.user(parts)
        assert isinstance(m.content, list)
        assert len(m.content) == 2

    def test_assistant_text(self):
        m = ChatMessage.assistant(content="I can help!")
        assert m.role == Role.ASSISTANT
        assert m.content == "I can help!"
        assert m.has_tool_calls() is False

    def test_assistant_with_tool_calls(self):
        tc = ToolCall.create("test", {})
        m = ChatMessage.assistant(tool_calls=[tc])
        assert m.has_tool_calls() is True
        assert len(m.tool_calls) == 1

    def test_assistant_with_reasoning(self):
        m = ChatMessage.assistant(content="answer", reasoning_content="thinking...")
        assert m.reasoning_content == "thinking..."

    def test_tool_result(self):
        m = ChatMessage.tool_result("call_123", "file contents here")
        assert m.role == Role.TOOL
        assert m.tool_call_id == "call_123"
        assert m.content == "file contents here"

    def test_to_dict_system(self):
        d = ChatMessage.system("prompt").to_dict()
        assert d == {"role": "system", "content": "prompt"}

    def test_to_dict_with_tool_calls(self):
        tc = ToolCall.create("run", {"cmd": "ls"})
        d = ChatMessage.assistant(tool_calls=[tc]).to_dict()
        assert "tool_calls" in d
        assert d["tool_calls"][0]["function"]["name"] == "run"

    def test_to_dict_with_reasoning(self):
        d = ChatMessage.assistant(content="x", reasoning_content="think").to_dict()
        assert d["reasoning_content"] == "think"

    def test_to_dict_tool_result(self):
        d = ChatMessage.tool_result("call_1", "output", name="view_file").to_dict()
        assert d["role"] == "tool"
        assert d["tool_call_id"] == "call_1"
        assert d["name"] == "view_file"

    def test_from_dict_system(self):
        m = ChatMessage.from_dict({"role": "system", "content": "prompt"})
        assert m.role == Role.SYSTEM
        assert m.content == "prompt"

    def test_from_dict_with_tool_calls(self):
        data = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "test", "arguments": "{}"}}],
        }
        m = ChatMessage.from_dict(data)
        assert m.has_tool_calls()
        assert m.tool_calls[0].id == "c1"

    def test_roundtrip(self):
        original = ChatMessage.assistant(content="hello", reasoning_content="hmm")
        d = original.to_dict()
        restored = ChatMessage.from_dict(d)
        assert restored.role == original.role
        assert restored.content == original.content
        assert restored.reasoning_content == original.reasoning_content

    def test_has_tool_calls_empty(self):
        m = ChatMessage.assistant(content="text", tool_calls=[])
        assert m.has_tool_calls() is False

    def test_has_tool_calls_none(self):
        m = ChatMessage.assistant(content="text")
        assert m.has_tool_calls() is False
