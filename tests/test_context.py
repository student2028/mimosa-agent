"""
Tests for cortex/context.py — Token estimation, message compaction, and truncation.
"""

import pytest
from unittest.mock import MagicMock, patch

from cortex.llm.context_window import (
    estimate_tokens,
    estimate_message_tokens,
    sum_tokens,
    partition_messages_for_compaction,
    truncate_messages,
    TruncationStats,
    RECENT_MESSAGES_KEEP,
    MAX_SINGLE_TOOL_OUTPUT_TOKENS,
)
from cortex.llm.message import ChatMessage, Role


class TestEstimateTokens:
    """Tests for the estimate_tokens function."""

    def test_empty_string(self):
        assert estimate_tokens("") == 0

    def test_none(self):
        assert estimate_tokens(None) == 0

    def test_simple_text(self):
        tokens = estimate_tokens("hello world")
        assert tokens > 0

    def test_longer_text_has_more_tokens(self):
        short = estimate_tokens("hi")
        long = estimate_tokens("The quick brown fox jumps over the lazy dog " * 10)
        assert long > short

    def test_multimodal_content_list(self):
        content = [
            {"type": "text", "text": "Describe this image"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,xyz"}},
        ]
        tokens = estimate_tokens(content)
        assert tokens > 512  # text part + ~512 for image

    def test_multimodal_empty_list(self):
        assert estimate_tokens([]) == 0


class TestEstimateMessageTokens:
    """Tests for per-message token estimation."""

    def test_simple_message(self):
        msg = ChatMessage(role=Role.USER, content="hello")
        tokens = estimate_message_tokens(msg)
        assert tokens >= 5  # 4 overhead + content

    def test_tool_calls_add_tokens(self):
        from cortex.llm.message import ToolCall, FunctionCall
        tc = ToolCall(
            id="tc_1",
            type="function",
            function=FunctionCall(name="search", arguments='{"q": "test"}'),
        )
        msg = ChatMessage(role=Role.ASSISTANT, content="", tool_calls=[tc])
        tokens = estimate_message_tokens(msg)
        assert tokens > 4  # Has tool call overhead

    def test_empty_content_message(self):
        msg = ChatMessage(role=Role.ASSISTANT, content="")
        tokens = estimate_message_tokens(msg)
        assert tokens >= 4  # At least role overhead


class TestSumTokens:
    """Tests for sum_tokens helper."""

    def test_empty_list(self):
        assert sum_tokens([]) == 0

    def test_multiple_messages(self):
        msgs = [
            ChatMessage(role=Role.USER, content="hello"),
            ChatMessage(role=Role.ASSISTANT, content="world"),
        ]
        total = sum_tokens(msgs)
        assert total > 0
        assert total == sum(estimate_message_tokens(m) for m in msgs)


class TestPartitionMessages:
    """Tests for message partitioning logic."""

    def test_basic_partition(self):
        msgs = [
            ChatMessage.system("sys"),
            ChatMessage(role=Role.USER, content="q1"),
            ChatMessage(role=Role.ASSISTANT, content="a1"),
            ChatMessage(role=Role.USER, content="q2"),
            ChatMessage(role=Role.ASSISTANT, content="a2"),
        ]
        system, old, recent = partition_messages_for_compaction(msgs, keep_recent=2)
        assert len(system) == 1
        assert system[0].content == "sys"
        assert len(recent) == 2
        assert len(old) == 2

    def test_all_recent(self):
        msgs = [
            ChatMessage(role=Role.USER, content="q1"),
            ChatMessage(role=Role.ASSISTANT, content="a1"),
        ]
        system, old, recent = partition_messages_for_compaction(msgs, keep_recent=10)
        assert len(system) == 0
        assert len(old) == 0
        assert len(recent) == 2

    def test_no_system_messages(self):
        msgs = [ChatMessage(role=Role.USER, content=f"msg{i}") for i in range(5)]
        system, old, recent = partition_messages_for_compaction(msgs, keep_recent=2)
        assert len(system) == 0
        assert len(old) == 3
        assert len(recent) == 2


class TestTruncateMessages:
    """Tests for the main truncation pipeline."""

    def test_short_messages_unchanged(self):
        msgs = [
            ChatMessage.system("system"),
            ChatMessage(role=Role.USER, content="hello"),
        ]
        result, stats = truncate_messages(msgs, max_tokens=128000)
        assert len(result) == 2
        assert stats.messages_dropped == 0

    def test_oversized_tool_output_trimmed(self):
        """Phase 1: Individual oversized tool outputs should be trimmed."""
        # Make content that exceeds MAX_SINGLE_TOOL_OUTPUT_TOKENS in actual tokens
        long_content = "x y z foo bar " * (MAX_SINGLE_TOOL_OUTPUT_TOKENS * 2)
        msgs = [
            ChatMessage.system("sys"),
            ChatMessage(role=Role.USER, content="run command"),
            ChatMessage(
                role=Role.TOOL,
                content=long_content,
                tool_call_id="tc_1",
            ),
        ]
        result, stats = truncate_messages(msgs, max_tokens=128000)
        # The tool output should be trimmed if it exceeded the per-message limit
        tool_msg = [m for m in result if m.role == Role.TOOL][0]
        if estimate_tokens(long_content) > MAX_SINGLE_TOOL_OUTPUT_TOKENS:
            assert stats.messages_trimmed >= 1
            assert len(tool_msg.content) < len(long_content)
            assert "truncated" in tool_msg.content

    def test_fallback_truncation_drops_old_messages(self):
        """Phase 3: Without LLM, old messages should be dropped."""
        msgs = [ChatMessage.system("sys")]
        # Add enough messages to exceed a small budget
        for i in range(20):
            msgs.append(ChatMessage(role=Role.USER, content=f"message {i} " * 100))
            msgs.append(ChatMessage(role=Role.ASSISTANT, content=f"response {i} " * 100))

        result, stats = truncate_messages(
            msgs, max_tokens=2000, max_output_tokens=500, llm_client=None,
        )
        assert stats.messages_dropped > 0
        assert len(result) < len(msgs)

    def test_stats_tracking(self):
        msgs = [
            ChatMessage.system("sys"),
            ChatMessage(role=Role.USER, content="hello"),
        ]
        result, stats = truncate_messages(msgs)
        assert stats.original_messages == 2
        assert stats.final_messages == 2
        assert stats.token_budget == 128000


class TestTruncationStats:
    """Tests for TruncationStats repr."""

    def test_repr_truncated(self):
        stats = TruncationStats(
            original_messages=10,
            final_messages=5,
            original_tokens=5000,
            final_tokens=2000,
            messages_dropped=5,
            compacted=False,
        )
        r = repr(stats)
        assert "truncated" in r
        assert "10→5" in r

    def test_repr_compacted(self):
        stats = TruncationStats(compacted=True)
        r = repr(stats)
        assert "compacted" in r
