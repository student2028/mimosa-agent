"""
Tool Registry — manages all registered tools.

Implements the core component registration pattern where tools are registered
at startup and looked up by name during the Agent loop.
"""

from __future__ import annotations

import logging
from typing import Any

from cortex.config.constants import BuiltinTool
from cortex.tools.base import StepHandler, StepType, Tool, ToolConverter

logger = logging.getLogger(__name__)


class ToolRegistry:
    """
    Central registry for all tools.

    In the core engine, tools are registered during CascadeManager initialization
    and looked up by step type during execution. The registry also provides
    the tool schemas to send to the LLM.
    """

    def __init__(self) -> None:
        self._converters: dict[str, ToolConverter] = {}
        self._handlers: dict[str, StepHandler] = {}

    def register(self, tool: Tool) -> None:
        """Register a combined Tool (converter + handler)."""
        name = tool.tool_name()
        self._converters[name] = tool
        self._handlers[name] = tool
        logger.debug(f"Registered tool: {name}")

    def register_converter(self, converter: ToolConverter) -> None:
        """Register just a ToolConverter (for schema generation)."""
        self._converters[converter.tool_name()] = converter

    def register_handler(self, name: str, handler: StepHandler) -> None:
        """Register just a StepHandler (for execution)."""
        self._handlers[name] = handler

    def get_converter(self, name: str) -> ToolConverter | None:
        """Get a ToolConverter by tool name."""
        return self._converters.get(name)

    def get_handler(self, name: str) -> StepHandler | None:
        """Get a StepHandler by tool name."""
        return self._handlers.get(name)

    def get_tool(self, name: str) -> Tool | None:
        """Get a combined Tool by name (if registered as such)."""
        converter = self._converters.get(name)
        if converter and isinstance(converter, Tool):
            return converter
        return None

    def has_tool(self, name: str) -> bool:
        """Check if a tool is registered."""
        return name in self._converters

    # Core tools that are always available regardless of whitelist
    ALWAYS_AVAILABLE = {BuiltinTool.ASK_USER_QUESTION, BuiltinTool.FINISH, BuiltinTool.INFORM}

    def get_openai_tools(
        self,
        exclude: set[str] | None = None,
        include: set[str] | None = None,
    ) -> list[dict]:
        """
        Get tool schemas in OpenAI format.

        Args:
            exclude: Blacklist — tools to skip.
            include: Whitelist — if non-empty, only these tools (plus core
                     tools like ask_user_question/finish/inform) are returned.
        """
        tools = []
        for name, converter in self._converters.items():
            if exclude and name in exclude:
                continue
            if include and name not in include and name not in self.ALWAYS_AVAILABLE:
                continue
            tools.append(converter.to_openai_tool())
        return tools

    def list_tool_names(self) -> list[str]:
        """List all registered tool names."""
        return list(self._converters.keys())

    def __len__(self) -> int:
        return len(self._converters)

    def __contains__(self, name: str) -> bool:
        return name in self._converters
