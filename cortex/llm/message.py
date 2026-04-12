"""
LLM Message types — ChatMessage, ToolCall, FunctionCall.

Implements the OpenAI Chat Completion API message format, which is the wire format
used by the original core engine (via robust internal clients).
"""

from __future__ import annotations

import json

from cortex.llm.sanitize import safe_json_loads_dict
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Role(str, Enum):
    """Message role in conversation."""
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass
class FunctionCall:
    """A function call description (name + arguments JSON string)."""
    name: str
    arguments: str  # JSON string

    def parsed_arguments(self) -> dict[str, Any]:
        """Parse arguments JSON string into a dict (with sanitization)."""
        return safe_json_loads_dict(self.arguments)

    def to_dict(self) -> dict:
        return {"name": self.name, "arguments": self.arguments}

    @classmethod
    def from_dict(cls, data: dict) -> FunctionCall:
        return cls(name=data["name"], arguments=data.get("arguments", "{}"))


@dataclass
class ToolCall:
    """
    A tool call from the LLM response.

    Maps to openai.ToolCall in the Go codebase:
      - id: unique call identifier
      - type: always "function"
      - function: FunctionCall with name + arguments
    """
    id: str
    type: str  # always "function"
    function: FunctionCall

    @classmethod
    def create(cls, name: str, arguments: dict[str, Any] | str) -> ToolCall:
        """Convenience factory to create a tool call."""
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments, ensure_ascii=False)
        return cls(
            id=f"call_{uuid.uuid4().hex[:24]}",
            type="function",
            function=FunctionCall(name=name, arguments=arguments),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "function": self.function.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> ToolCall:
        return cls(
            id=data["id"],
            type=data.get("type", "function"),
            function=FunctionCall.from_dict(data["function"]),
        )


@dataclass
class ChatMessage:
    """
    A single message in the conversation.

    Supports all OpenAI Chat API roles:
      - system: system prompt
      - user: user input (can include multi-part content)
      - assistant: LLM response (may include tool_calls)
      - tool: tool execution result

    ``content`` may be a plain string or a multimodal list of parts
    (OpenAI-style: ``[{"type": "text", "text": "..."}, {"type": "image_url", ...}]``).
    """
    role: Role
    content: str | list | None = None
    name: str | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    refusal: str | None = None
    reasoning_content: str | None = None  # For thinking models (Kimi-K2.5, DeepSeek-R1, etc.)

    # Metadata (not sent to LLM, used internally)
    _metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def system(cls, content: str | list) -> ChatMessage:
        """Create a system message (string or multimodal / cache blocks list)."""
        return cls(role=Role.SYSTEM, content=content)

    @classmethod
    def user(cls, content: str | list) -> ChatMessage:
        """Create a user message. content may be a plain string or a multimodal parts list."""
        return cls(role=Role.USER, content=content)

    @classmethod
    def assistant(
        cls,
        content: str | None = None,
        tool_calls: list[ToolCall] | None = None,
        reasoning_content: str | None = None,
    ) -> ChatMessage:
        """Create an assistant message."""
        return cls(role=Role.ASSISTANT, content=content, tool_calls=tool_calls,
                   reasoning_content=reasoning_content)

    @classmethod
    def tool_result(cls, tool_call_id: str, content: str | list, name: str | None = None) -> ChatMessage:
        """Create a tool result message.

        ``content`` may be a plain string or a multimodal parts list
        (e.g. for returning screenshots alongside text).
        """
        return cls(role=Role.TOOL, content=content, tool_call_id=tool_call_id, name=name)

    def to_dict(self) -> dict:
        """Convert to OpenAI API format dict."""
        d: dict[str, Any] = {"role": self.role.value}
        if self.content is not None:
            d["content"] = self.content
        elif self.role == Role.ASSISTANT and self.tool_calls:
            d["content"] = ""
        if self.name is not None:
            d["name"] = self.name
        if self.tool_calls:
            d["tool_calls"] = [tc.to_dict() for tc in self.tool_calls]
        if self.tool_call_id is not None:
            d["tool_call_id"] = self.tool_call_id
        if self.refusal is not None:
            d["refusal"] = self.refusal
        if self.reasoning_content is not None:
            d["reasoning_content"] = self.reasoning_content
        return d

    @classmethod
    def from_dict(cls, data: dict) -> ChatMessage:
        """Parse from OpenAI API format dict."""
        tool_calls = None
        if "tool_calls" in data and data["tool_calls"]:
            tool_calls = [ToolCall.from_dict(tc) for tc in data["tool_calls"]]
        return cls(
            role=Role(data["role"]),
            content=data.get("content"),
            name=data.get("name"),
            tool_calls=tool_calls,
            tool_call_id=data.get("tool_call_id"),
            refusal=data.get("refusal"),
            reasoning_content=data.get("reasoning_content"),
        )

    def has_tool_calls(self) -> bool:
        """Check if this message contains tool calls."""
        return bool(self.tool_calls)
