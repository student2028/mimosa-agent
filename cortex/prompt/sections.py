"""
Prompt Section system — pluggable, overridable prompt sections.

Implements the CumulativePromptBuilder with SectionOverrideMode.
Each section represents a logical part of the prompt (system, memory,
tools, context, history, user input) that can be independently
configured per mode (Ask/Plan/Code).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class SectionOverrideMode(str, Enum):
    """How a section's content is combined with defaults."""
    NONE = "none"         # Use default content only
    PREPEND = "prepend"   # Insert override before default
    APPEND = "append"     # Insert override after default
    OVERRIDE = "override" # Replace default entirely


@dataclass
class PromptSection:
    """
    A single section of the prompt.

    Sections are assembled in order by the PromptBuilder to produce
    the final prompt. Each section has a name, default content, and
    optional override content with a mode (PREPEND/APPEND/OVERRIDE).
    """
    name: str
    content: str = ""
    override_content: str | None = None
    override_mode: SectionOverrideMode = SectionOverrideMode.NONE
    enabled: bool = True
    priority: int = 0  # Lower = earlier in prompt

    def build(self) -> str:
        """Build the final section content with overrides applied."""
        if not self.enabled:
            return ""

        if self.override_content is None or self.override_mode == SectionOverrideMode.NONE:
            return self.content

        if self.override_mode == SectionOverrideMode.OVERRIDE:
            return self.override_content
        elif self.override_mode == SectionOverrideMode.PREPEND:
            return f"{self.override_content}\n\n{self.content}"
        elif self.override_mode == SectionOverrideMode.APPEND:
            return f"{self.content}\n\n{self.override_content}"

        return self.content


@dataclass
class PromptProfile:
    """
    A complete prompt profile for a specific mode.

    Defines system prompt content, allowed tools, and section overrides.
    """
    mode_name: str
    system_prompt: str
    allowed_tool_categories: list[str] = field(default_factory=list)
    blocked_tools: list[str] = field(default_factory=list)
    section_overrides: dict[str, tuple[str, SectionOverrideMode]] = field(default_factory=dict)
    max_output_length: int | None = None  # Hint for response length

    def is_tool_allowed(self, tool_name: str, tool_category: str = "") -> bool:
        """Check if a tool is allowed in this mode."""
        if tool_name in self.blocked_tools:
            return False
        if not self.allowed_tool_categories:
            return True  # No category filter = allow all
        return tool_category in self.allowed_tool_categories
