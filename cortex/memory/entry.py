"""Archival memory entry model."""

from __future__ import annotations

import time
import uuid
from typing import Any

from cortex.memory.types import MemorySource, MemoryTrigger


class Memory:
    """A single memory entry."""

    __slots__ = (
        "id",
        "content",
        "source",
        "trigger",
        "glob_pattern",
        "tags",
        "created_at",
        "updated_at",
        "access_count",
        "last_accessed_at",
        "conversation_id",
        "metadata",
    )

    def __init__(
        self,
        id: str | None = None,
        content: str = "",
        source: MemorySource = MemorySource.USER,
        trigger: MemoryTrigger = MemoryTrigger.ALWAYS_ON,
        glob_pattern: str | None = None,
        tags: list[str] | None = None,
        created_at: float | None = None,
        updated_at: float | None = None,
        access_count: int = 0,
        last_accessed_at: float = 0.0,
        conversation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        self.id = id or uuid.uuid4().hex[:16]
        self.content = content
        self.source = source
        self.trigger = trigger
        self.glob_pattern = glob_pattern
        self.tags = tags or []
        self.created_at = created_at or time.time()
        self.updated_at = updated_at or time.time()
        self.access_count = access_count
        self.last_accessed_at = last_accessed_at
        self.conversation_id = conversation_id
        self.metadata = metadata or {}

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "content": self.content,
            "source": self.source.value,
            "trigger": self.trigger.value,
            "glob_pattern": self.glob_pattern,
            "tags": self.tags,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "access_count": self.access_count,
            "last_accessed_at": self.last_accessed_at,
            "conversation_id": self.conversation_id,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Memory:
        return cls(
            id=data.get("id"),
            content=data.get("content", ""),
            source=MemorySource(data.get("source", "user")),
            trigger=MemoryTrigger(data.get("trigger", "always_on")),
            glob_pattern=data.get("glob_pattern"),
            tags=data.get("tags", []),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
            access_count=data.get("access_count", 0),
            last_accessed_at=data.get("last_accessed_at", 0.0),
            conversation_id=data.get("conversation_id"),
            metadata=data.get("metadata", {}),
        )
