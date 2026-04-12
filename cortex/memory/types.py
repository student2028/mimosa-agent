"""
Memory type definitions.

Implements the CORTEX_MEMORY_* enums from the core engine:
  - MemorySource (CASCADE, USER, AUTO_CASCADE)
  - MemoryTrigger (ALWAYS_ON, MANUAL, MODEL_DECISION, GLOB)
  - MemoryActionType (CREATE, UPDATE, DELETE)
"""

from __future__ import annotations

from enum import Enum


class MemorySource(str, Enum):
    """Where the memory originated (from CORTEX_MEMORY_SOURCE_*)."""
    UNSPECIFIED = "unspecified"
    CASCADE = "cascade"           # From active Cascade conversation
    USER = "user"                 # Explicitly created by user
    AUTO_CASCADE = "auto_cascade"  # From automated Cascade runs
    KNOWLEDGE = "knowledge"        # From knowledge item distillation


class MemoryTrigger(str, Enum):
    """When a memory should be activated (from CORTEX_MEMORY_TRIGGER_*)."""
    UNSPECIFIED = "unspecified"
    ALWAYS_ON = "always_on"             # Auto-injected every turn within scope
    MANUAL = "manual"                   # Only surfaced by explicit memory search/review
    MODEL_DECISION = "model_decision"   # Searchable, but not auto-injected
    GLOB = "glob"                       # Auto-injected when active files match

    def auto_activates(self) -> bool:
        """Whether the runtime should surface this memory without a search call."""
        return self in (self.ALWAYS_ON, self.GLOB)

    def searchable(self) -> bool:
        """Whether this memory participates in retrieval queries."""
        return self in (self.ALWAYS_ON, self.MANUAL, self.MODEL_DECISION, self.GLOB)


class MemoryActionType(str, Enum):
    """Memory operation type (from MEMORY_ACTION_TYPE_*)."""
    UNSPECIFIED = "unspecified"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
