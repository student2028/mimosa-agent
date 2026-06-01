"""Tool-call parsers, completion result types, and embedded reasoning tag handling."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from cortex.llm.message import ChatMessage, ToolCall
from cortex.llm.sanitize import safe_json_loads


_EMBEDDED_REASONING_TAGS: dict[str, str] = {
    "<thought>": "</thought>",
    "<think>": "</think>",
}
_EMBEDDED_REASONING_MAX_OPEN = max(len(tag) for tag in _EMBEDDED_REASONING_TAGS)
_EMBEDDED_REASONING_MAX_CLOSE = max(len(tag) for tag in _EMBEDDED_REASONING_TAGS.values())


class EmbeddedReasoningTagParser:
    """Split `<thought>/<think>` blocks out of assistant text streams."""

    def __init__(self) -> None:
        self._buffer = ""
        self._in_reasoning = False
        self._close_tag = ""

    def feed(self, text: str) -> list[tuple[str, str]]:
        if not text:
            return []
        self._buffer += text
        return self._drain(final=False)

    def flush(self) -> list[tuple[str, str]]:
        return self._drain(final=True)

    def _drain(self, *, final: bool) -> list[tuple[str, str]]:
        events: list[tuple[str, str]] = []

        while self._buffer:
            lower_buffer = self._buffer.lower()

            if not self._in_reasoning:
                next_open = min(
                    ((lower_buffer.find(open_tag), open_tag) for open_tag in _EMBEDDED_REASONING_TAGS if lower_buffer.find(open_tag) != -1),
                    default=None,
                    key=lambda item: item[0],
                )
                if next_open is None:
                    if not final and len(self._buffer) < _EMBEDDED_REASONING_MAX_OPEN:
                        break
                    if not final:
                        emit = self._buffer[:-(_EMBEDDED_REASONING_MAX_OPEN - 1)]
                        self._buffer = self._buffer[-(_EMBEDDED_REASONING_MAX_OPEN - 1):]
                    else:
                        emit = self._buffer
                        self._buffer = ""
                    if emit:
                        events.append(("content", emit))
                    break

                idx, open_tag = next_open
                if idx > 0:
                    events.append(("content", self._buffer[:idx]))
                self._buffer = self._buffer[idx + len(open_tag):]
                self._in_reasoning = True
                self._close_tag = _EMBEDDED_REASONING_TAGS[open_tag]
                continue

            close_idx = lower_buffer.find(self._close_tag)
            if close_idx == -1:
                if not final and len(self._buffer) < _EMBEDDED_REASONING_MAX_CLOSE:
                    break
                if not final:
                    emit = self._buffer[:-(_EMBEDDED_REASONING_MAX_CLOSE - 1)]
                    self._buffer = self._buffer[-(_EMBEDDED_REASONING_MAX_CLOSE - 1):]
                else:
                    emit = self._buffer
                    self._buffer = ""
                if emit:
                    events.append(("thinking", emit))
                break

            if close_idx > 0:
                events.append(("thinking", self._buffer[:close_idx]))
            self._buffer = self._buffer[close_idx + len(self._close_tag):]
            self._in_reasoning = False
            self._close_tag = ""

        return events


class RetryableLLMError(RuntimeError):
    """Raised when an LLM request failed in a way that is safe to retry."""


@dataclass
class CompletionUsage:
    """Token usage info from a completion."""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass
class CompletionResult:
    """Result from a chat completion call."""
    message: ChatMessage
    usage: CompletionUsage = field(default_factory=CompletionUsage)
    model: str = ""
    finish_reason: str | None = None
    latency_ms: float = 0.0

    @property
    def has_tool_calls(self) -> bool:
        return self.message.has_tool_calls()


class HermesToolCallParser:
    """
    Parse Hermes-style tool calls from plain text responses.

    Some models (Hermes/Mistral) emit tool calls in a special text format:
      [TOOL_CALLS][{"name": "...", "arguments": {...}}]

    The original binary has `tool_parsers.hermesToolCall` for this.
    """

    HERMES_PATTERN = re.compile(
        r'\[TOOL_CALLS\]\s*(\[.*\])', re.DOTALL
    )

    @classmethod
    def parse(cls, text: str) -> list[ToolCall] | None:
        """Try to parse Hermes-format tool calls from text. Returns None if not found."""
        match = cls.HERMES_PATTERN.search(text)
        if not match:
            return None
        try:
            calls_data = safe_json_loads(match.group(1))
            if not isinstance(calls_data, list):
                return None
            result = []
            for call in calls_data:
                args = call.get("arguments", {})
                if isinstance(args, dict):
                    args = json.dumps(args, ensure_ascii=False)
                result.append(ToolCall.create(call["name"], args))
            return result
        except (KeyError, TypeError):
            return None


class XMLToolCallParser:
    """
    Parse XML-style tool calls embedded in text.

    The original binary parses tags like:
      <replace_file_content>...</replace_file_content>
      <function=tool_name>{"arg": "val"}</function>

    This handles the <function=name> format.
    """

    FUNC_PATTERN = re.compile(
        r'<function=([^>]+)>(.*?)</function>', re.DOTALL
    )

    @classmethod
    def parse(cls, text: str) -> list[ToolCall] | None:
        """Try to parse XML function calls from text."""
        matches = cls.FUNC_PATTERN.findall(text)
        if not matches:
            return None
        result = []
        for name, args_str in matches:
            args = safe_json_loads(args_str.strip())
            if isinstance(args, dict):
                result.append(ToolCall.create(name, args))
            else:
                result.append(ToolCall.create(name, args_str.strip()))
        return result


class JsonCodeBlockParser:
    """
    Parse JSON-based tool calls from text content.

    Some models (DeepSeek V3, Qwen, etc.) emit tool calls as JSON objects
    in content text rather than using native tool_calls. Handles formats:

    1. JSON code block: ```json\n{"name": "run_command", "parameters": {...}}\n```
    2. Bare JSON object with "name" key: {"name": "run_command", "parameters": {...}}
    3. Markdown bold + JSON: **run_command**\n```json\n{...}\n```
    """

    # Match ```json ... ``` code blocks containing tool call objects
    CODE_BLOCK_PATTERN = re.compile(
        r'```(?:json)?\s*\n?\s*(\{[^`]*?"(?:name|CommandLine|AbsolutePath|TargetFile|Query|DirectoryPath)"[^`]*?\})\s*\n?```',
        re.DOTALL
    )

    # Match bare JSON objects that look like tool calls: {"name": "...", "parameters": {...}}
    BARE_JSON_PATTERN = re.compile(
        r'\{\s*"name"\s*:\s*"([^"]+)"\s*,\s*"(?:parameters|arguments)"\s*:\s*(\{.*?\})\s*\}',
        re.DOTALL
    )

    @classmethod
    def parse(cls, text: str, available_tools: list[str] | None = None) -> list[ToolCall] | None:
        """
        Try to parse JSON tool call objects from text content.
        Returns None if no tool calls found.
        """
        results = []

        # Strategy 1: Look for ```json code blocks with tool call structure
        for match in cls.CODE_BLOCK_PATTERN.finditer(text):
            json_str = match.group(1)
            parsed = cls._try_parse_tool_json(json_str, available_tools)
            if parsed:
                results.extend(parsed)

        if results:
            return results

        # Strategy 2: Look for bare {"name": "...", "parameters": {...}} objects
        for match in cls.BARE_JSON_PATTERN.finditer(text):
            name = match.group(1)
            args_str = match.group(2)
            if available_tools and name not in available_tools:
                continue
            args = safe_json_loads(args_str)
            if isinstance(args, dict):
                results.append(ToolCall.create(name, args))

        return results if results else None

    @classmethod
    def _try_parse_tool_json(cls, json_str: str, available_tools: list[str] | None) -> list[ToolCall] | None:
        """Try to parse a JSON string as a tool call (with sanitization)."""
        data = safe_json_loads(json_str)
        if data is None:
            return None

        if not isinstance(data, dict):
            return None

        # Format: {"name": "tool_name", "parameters": {...}}
        if "name" in data:
            name = data["name"]
            if available_tools and name not in available_tools:
                return None
            args = data.get("parameters") or data.get("arguments") or {}
            return [ToolCall.create(name, args)]

        # Format: {"CommandLine": "...", "Cwd": "..."} — raw arguments
        # Check if any key matches a known tool parameter pattern
        if available_tools:
            for tool_name in available_tools:
                # Heuristic: check known parameter keys
                param_map = {
                    "run_command": "CommandLine",
                    "view_file": "AbsolutePath",
                    "write_to_file": "TargetFile",
                    "grep_search": "Query",
                    "list_directory": "DirectoryPath",
                    "find": "SearchDirectory",
                    "search_web": "Query",
                    "read_url_content": "Url",
                    "replace_file_content": "TargetFile",
                }
                key = param_map.get(tool_name)
                if key and key in data:
                    return [ToolCall.create(tool_name, data)]

        return None
