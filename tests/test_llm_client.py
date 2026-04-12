"""
Tests for cortex/llm/client.py — tool call parsers and LLMClient utilities.
"""

import json
import pytest

from cortex.llm.client import (
    CompletionUsage,
    CompletionResult,
    EmbeddedReasoningTagParser,
    HermesToolCallParser,
    XMLToolCallParser,
    JsonCodeBlockParser,
    LLMClient,
)
from cortex.llm.message import ChatMessage, FunctionCall, ToolCall


# ── CompletionUsage & CompletionResult ───────────────────────────────

class TestCompletionUsage:
    def test_default_values(self):
        u = CompletionUsage()
        assert u.prompt_tokens == 0
        assert u.completion_tokens == 0
        assert u.total_tokens == 0

    def test_custom_values(self):
        u = CompletionUsage(100, 50, 150)
        assert u.prompt_tokens == 100
        assert u.total_tokens == 150


class TestCompletionResult:
    def test_has_tool_calls_false(self):
        r = CompletionResult(message=ChatMessage.assistant(content="hello"))
        assert r.has_tool_calls is False

    def test_has_tool_calls_true(self):
        from cortex.llm.message import ToolCall
        tc = ToolCall.create("test", {})
        r = CompletionResult(message=ChatMessage.assistant(tool_calls=[tc]))
        assert r.has_tool_calls is True


# ── HermesToolCallParser ─────────────────────────────────────────────

class TestHermesToolCallParser:
    def test_valid_hermes(self):
        text = '[TOOL_CALLS][{"name": "run_command", "arguments": {"cmd": "ls"}}]'
        result = HermesToolCallParser.parse(text)
        assert result is not None
        assert len(result) == 1
        assert result[0].function.name == "run_command"

    def test_multiple_calls(self):
        text = '[TOOL_CALLS][{"name": "view_file", "arguments": {"path": "a.py"}}, {"name": "view_file", "arguments": {"path": "b.py"}}]'
        result = HermesToolCallParser.parse(text)
        assert result is not None
        assert len(result) == 2

    def test_no_match(self):
        assert HermesToolCallParser.parse("just plain text") is None

    def test_malformed_json(self):
        text = "[TOOL_CALLS][not valid json"
        assert HermesToolCallParser.parse(text) is None

    def test_non_list_json(self):
        text = '[TOOL_CALLS]{"name": "test"}'
        assert HermesToolCallParser.parse(text) is None


# ── XMLToolCallParser ────────────────────────────────────────────────

class TestXMLToolCallParser:
    def test_valid_xml(self):
        text = '<function=run_command>{"CommandLine": "ls"}</function>'
        result = XMLToolCallParser.parse(text)
        assert result is not None
        assert len(result) == 1
        assert result[0].function.name == "run_command"

    def test_multiple_xml(self):
        text = '<function=view_file>{"path": "a.py"}</function>\n<function=view_file>{"path": "b.py"}</function>'
        result = XMLToolCallParser.parse(text)
        assert result is not None
        assert len(result) == 2

    def test_no_match(self):
        assert XMLToolCallParser.parse("no function tags here") is None

    def test_non_json_args(self):
        text = '<function=test>not json at all</function>'
        result = XMLToolCallParser.parse(text)
        assert result is not None
        assert len(result) == 1  # still creates call with raw string


# ── JsonCodeBlockParser ──────────────────────────────────────────────

class TestJsonCodeBlockParser:
    def test_json_code_block(self):
        text = '```json\n{"name": "run_command", "parameters": {"CommandLine": "ls"}}\n```'
        result = JsonCodeBlockParser.parse(text, available_tools=["run_command"])
        assert result is not None
        assert result[0].function.name == "run_command"

    def test_bare_json(self):
        text = '{"name": "view_file", "parameters": {"AbsolutePath": "/tmp/test.py"}}'
        result = JsonCodeBlockParser.parse(text, available_tools=["view_file"])
        assert result is not None

    def test_no_match(self):
        assert JsonCodeBlockParser.parse("just plain text") is None

    def test_unknown_tool_filtered(self):
        text = '{"name": "dangerous_tool", "parameters": {"x": 1}}'
        result = JsonCodeBlockParser.parse(text, available_tools=["safe_tool"])
        assert result is None


# ── LLMClient utility methods ────────────────────────────────────────

class TestLLMClientRetryLogic:
    def test_should_retry_timeout(self):
        c = LLMClient(api_key="test")
        assert c._should_retry_error(TimeoutError("timeout")) is True

    def test_should_retry_connection(self):
        c = LLMClient(api_key="test")
        assert c._should_retry_error(ConnectionError("conn")) is True

    def test_should_not_retry_value(self):
        c = LLMClient(api_key="test")
        assert c._should_retry_error(ValueError("bad")) is False

    def test_should_retry_status_429(self):
        c = LLMClient(api_key="test")
        err = RuntimeError("rate limited")
        err.status_code = 429
        assert c._should_retry_error(err) is True

    def test_should_not_retry_status_401(self):
        c = LLMClient(api_key="test")
        err = RuntimeError("unauthorized")
        err.status_code = 401
        assert c._should_retry_error(err) is False

    def test_should_retry_status_500(self):
        c = LLMClient(api_key="test")
        err = RuntimeError("server error")
        err.status_code = 500
        assert c._should_retry_error(err) is True

    def test_retry_delay_increases(self):
        c = LLMClient(api_key="test", retry_base_delay=1.0, retry_max_delay=10.0)
        d1 = c._retry_delay(1)
        d2 = c._retry_delay(2)
        d3 = c._retry_delay(3)
        assert d1 < d2 < d3  # exponential backoff

    def test_retry_delay_capped(self):
        c = LLMClient(api_key="test", retry_base_delay=1.0, retry_max_delay=2.0)
        d = c._retry_delay(10)  # should be capped
        assert d <= 2.0 * 1.3 + 0.1  # cap + max jitter

    def test_format_error(self):
        result = LLMClient._format_error(ValueError("bad input"))
        assert "ValueError" in result
        assert "bad input" in result


class TestLLMClientInit:
    def test_defaults(self):
        c = LLMClient(api_key="test")
        assert c.api_key == "test"
        assert c.max_retries == 2
        assert c._client is None

    def test_custom_params(self):
        c = LLMClient(
            api_key="k", api_base="http://localhost:8080/v1",
            default_model="gpt-4o", timeout=60.0, max_retries=5,
        )
        assert c.api_base == "http://localhost:8080/v1"
        assert c.max_retries == 5

    def test_negative_retries_clamped(self):
        c = LLMClient(api_key="k", max_retries=-5)
        assert c.max_retries == 0


class TestEmbeddedReasoningExtraction:
    def test_strip_embedded_thought_tags_from_content(self):
        content, reasoning = LLMClient._strip_embedded_reasoning_tags(
            "<thought>内部分析</thought>最终答案"
        )

        assert content == "最终答案"
        assert reasoning == "内部分析"

    def test_merge_embedded_thought_with_existing_reasoning(self):
        content, reasoning = LLMClient._strip_embedded_reasoning_tags(
            "<think>step 1</think>done",
            existing_reasoning="native reasoning",
        )

        assert content == "done"
        assert reasoning == "native reasoning\n\nstep 1"

    def test_stream_parser_handles_split_tags(self):
        parser = EmbeddedReasoningTagParser()
        events = []
        events.extend(parser.feed("<tho"))
        events.extend(parser.feed("ught>plan"))
        events.extend(parser.feed("</th"))
        events.extend(parser.feed("ought>答案"))
        events.extend(parser.flush())

        assert events == [
            ("thinking", "plan"),
            ("content", "答案"),
        ]


class TestLLMClientRequestSanitization:
    def test_build_request_kwargs_repairs_malformed_history_tool_call_arguments(self):
        client = LLMClient(api_key="test")
        bad_args = (
            '{"Message": "hello</think>\\n</function>\\n</seed:tool_call>'
        )
        messages = [
            ChatMessage.user("question"),
            ChatMessage.assistant(
                content="summarize",
                tool_calls=[
                    ToolCall(
                        id="call_finish",
                        type="function",
                        function=FunctionCall(name="finish", arguments=bad_args),
                    )
                ],
            ),
        ]

        _, request_kwargs = client._build_request_kwargs(
            messages=messages,
            tools=None,
            model_name="gemma-4-31b-it",
            temperature=0.2,
            max_tokens=None,
            extra_kwargs={},
        )

        repaired = request_kwargs["messages"][1]["tool_calls"][0]["function"]["arguments"]
        assert json.loads(repaired) == {
            "Message": "hello</think>\n</function>\n</seed:tool_call>"
        }
