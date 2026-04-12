"""Arena data models — core dataclasses for arena entities."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from cortex.arena.enums import (
    ArtifactKind,
    DiscussionStance,
    DiscussionStatus,
    ParticipantKind,
    WorkItemStatus,
)
from cortex.arena.memory import ParticipantMemory


@dataclass
class DiscussionSignal:
    signal_id: str
    participant_id: str
    participant_name: str
    stance: DiscussionStance
    issue: str = ""
    target: str = ""
    resolution: str = ""
    terminate: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "participant_id": self.participant_id,
            "participant_name": self.participant_name,
            "stance": self.stance.value,
            "issue": self.issue,
            "target": self.target,
            "resolution": self.resolution,
            "terminate": self.terminate,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DiscussionSignal:
        stance_raw = str(data.get("stance") or DiscussionStance.NEUTRAL.value)
        try:
            stance = DiscussionStance(stance_raw)
        except ValueError:
            stance = DiscussionStance.NEUTRAL
        return cls(
            signal_id=str(data.get("signal_id") or uuid.uuid4().hex[:16]),
            participant_id=str(data.get("participant_id") or ""),
            participant_name=str(data.get("participant_name") or ""),
            stance=stance,
            issue=str(data.get("issue") or ""),
            target=str(data.get("target") or ""),
            resolution=str(data.get("resolution") or ""),
            terminate=str(data.get("terminate") or ""),
            created_at=float(data.get("created_at") or time.time()),
        )


@dataclass
class ArenaTaskState:
    """Structured task context visible to every participant each turn."""
    goal: str = ""
    progress: list[str] = field(default_factory=list)
    consensus: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)

    def render(self) -> str:
        parts: list[str] = []
        if self.goal:
            parts.append(f"Goal: {self.goal}")
        if self.progress:
            recent = self.progress[-10:]
            parts.append("Progress (recent):\n" + "\n".join(f"- {p}" for p in recent))
        if self.consensus:
            parts.append("Consensus:\n" + "\n".join(f"- {c}" for c in self.consensus))
        if self.open_questions:
            recent_q = self.open_questions[-5:]
            parts.append("Open questions:\n" + "\n".join(f"- {q}" for q in recent_q))
        if not parts:
            return ""
        return "<task_state>\n" + "\n".join(parts) + "\n</task_state>"

    def is_empty(self) -> bool:
        return not self.goal and not self.progress and not self.consensus and not self.open_questions

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "progress": list(self.progress),
            "consensus": list(self.consensus),
            "open_questions": list(self.open_questions),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArenaTaskState:
        return cls(
            goal=str(data.get("goal") or ""),
            progress=list(data.get("progress") or []),
            consensus=list(data.get("consensus") or []),
            open_questions=list(data.get("open_questions") or []),
        )

    def query_text(self) -> str:
        parts = [self.goal, *self.progress, *self.consensus, *self.open_questions]
        return "\n".join(part for part in parts if part)


@dataclass
class ArenaParticipant:
    participant_id: str
    name: str
    kind: ParticipantKind
    role_prompt: str = ""
    model: str = ""
    cascade_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    memory: ParticipantMemory = field(default_factory=ParticipantMemory)
    created_at: float = field(default_factory=time.time)
    last_active: float = field(default_factory=time.time)
    silent_turn_count: int = 0
    degraded: bool = False
    degraded_reason: str = ""
    degraded_at: float = 0.0
    last_error: str = ""

    def touch(self) -> None:
        self.last_active = time.time()

    @property
    def silence_threshold(self) -> int:
        raw = self.metadata.get("silence_threshold", 2)
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return 2

    def mark_silent(self, reason: str = "empty_output") -> bool:
        self.silent_turn_count += 1
        self.last_error = reason
        if self.silent_turn_count >= self.silence_threshold:
            self.degraded = True
            self.degraded_reason = reason
            self.degraded_at = time.time()
            return True
        return False

    def mark_error(self, error: str) -> None:
        self.last_error = error.strip()

    def mark_recovered(self) -> None:
        self.silent_turn_count = 0
        self.degraded = False
        self.degraded_reason = ""
        self.degraded_at = 0.0
        self.last_error = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "participant_id": self.participant_id,
            "name": self.name,
            "kind": self.kind.value,
            "role_prompt": self.role_prompt,
            "model": self.model,
            "cascade_id": self.cascade_id,
            "metadata": self.metadata,
            "memory_stats": self.memory.stats(),
            "health": {
                "silent_turn_count": self.silent_turn_count,
                "degraded": self.degraded,
                "degraded_reason": self.degraded_reason,
                "degraded_at": self.degraded_at,
                "last_error": self.last_error,
                "silence_threshold": self.silence_threshold,
            },
            "created_at": self.created_at,
            "last_active": self.last_active,
        }

    def to_persisted_dict(self) -> dict[str, Any]:
        return {
            "participant_id": self.participant_id,
            "name": self.name,
            "kind": self.kind.value,
            "role_prompt": self.role_prompt,
            "model": self.model,
            "cascade_id": self.cascade_id,
            "metadata": dict(self.metadata),
            "memory": self.memory.to_dict(),
            "created_at": self.created_at,
            "last_active": self.last_active,
            "silent_turn_count": self.silent_turn_count,
            "degraded": self.degraded,
            "degraded_reason": self.degraded_reason,
            "degraded_at": self.degraded_at,
            "last_error": self.last_error,
        }

    @classmethod
    def from_persisted_dict(cls, data: dict[str, Any]) -> ArenaParticipant:
        kind_raw = str(data.get("kind") or ParticipantKind.AGENT.value)
        try:
            kind = ParticipantKind(kind_raw)
        except ValueError:
            kind = ParticipantKind.AGENT
        return cls(
            participant_id=str(data.get("participant_id") or uuid.uuid4().hex[:16]),
            name=str(data.get("name") or ""),
            kind=kind,
            role_prompt=str(data.get("role_prompt") or ""),
            model=str(data.get("model") or ""),
            cascade_id=str(data.get("cascade_id") or ""),
            metadata=dict(data.get("metadata") or {}),
            memory=ParticipantMemory.from_dict(dict(data.get("memory") or {})),
            created_at=float(data.get("created_at") or time.time()),
            last_active=float(data.get("last_active") or time.time()),
            silent_turn_count=max(0, int(data.get("silent_turn_count") or 0)),
            degraded=bool(data.get("degraded")),
            degraded_reason=str(data.get("degraded_reason") or ""),
            degraded_at=float(data.get("degraded_at") or 0.0),
            last_error=str(data.get("last_error") or ""),
        )


@dataclass
class ArenaMessage:
    message_id: str
    arena_id: str
    participant_id: str
    participant_name: str
    kind: str
    content: str
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def handoff_target(self) -> str | None:
        return self.metadata.get("handoff_to")

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "arena_id": self.arena_id,
            "participant_id": self.participant_id,
            "participant_name": self.participant_name,
            "kind": self.kind,
            "content": self.content,
            "created_at": self.created_at,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArenaMessage:
        return cls(
            message_id=str(data.get("message_id") or uuid.uuid4().hex[:16]),
            arena_id=str(data.get("arena_id") or ""),
            participant_id=str(data.get("participant_id") or ""),
            participant_name=str(data.get("participant_name") or ""),
            kind=str(data.get("kind") or "message"),
            content=str(data.get("content") or ""),
            created_at=float(data.get("created_at") or time.time()),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class ArenaEvent:
    event_id: str
    arena_id: str
    event_type: str
    payload: dict[str, Any]
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "arena_id": self.arena_id,
            "event_type": self.event_type,
            "payload": self.payload,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArenaEvent:
        return cls(
            event_id=str(data.get("event_id") or uuid.uuid4().hex[:16]),
            arena_id=str(data.get("arena_id") or ""),
            event_type=str(data.get("event_type") or ""),
            payload=dict(data.get("payload") or {}),
            created_at=float(data.get("created_at") or time.time()),
        )


@dataclass
class WorkItem:
    work_item_id: str
    title: str
    description: str = ""
    status: WorkItemStatus = WorkItemStatus.PENDING
    assigned_agent_profile_id: str = ""
    depends_on: list[str] = field(default_factory=list)
    artifact_ids: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "work_item_id": self.work_item_id,
            "title": self.title,
            "description": self.description,
            "status": self.status.value,
            "assigned_agent_profile_id": self.assigned_agent_profile_id,
            "depends_on": list(self.depends_on),
            "artifact_ids": list(self.artifact_ids),
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkItem":
        status_raw = str(data.get("status") or WorkItemStatus.PENDING.value)
        try:
            status = WorkItemStatus(status_raw)
        except ValueError:
            status = WorkItemStatus.PENDING
        return cls(
            work_item_id=str(data.get("work_item_id") or uuid.uuid4().hex[:16]),
            title=str(data.get("title") or ""),
            description=str(data.get("description") or ""),
            status=status,
            assigned_agent_profile_id=str(data.get("assigned_agent_profile_id") or ""),
            depends_on=[str(item).strip() for item in list(data.get("depends_on") or []) if str(item).strip()],
            artifact_ids=[str(item).strip() for item in list(data.get("artifact_ids") or []) if str(item).strip()],
            metadata=dict(data.get("metadata") or {}),
            created_at=float(data.get("created_at") or time.time()),
            updated_at=float(data.get("updated_at") or data.get("created_at") or time.time()),
        )


@dataclass
class ArenaArtifact:
    artifact_id: str
    kind: ArtifactKind
    title: str
    content: str
    work_item_id: str = ""
    created_by: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_id": self.artifact_id,
            "kind": self.kind.value,
            "title": self.title,
            "content": self.content,
            "work_item_id": self.work_item_id,
            "created_by": self.created_by,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ArenaArtifact":
        kind_raw = str(data.get("kind") or ArtifactKind.NOTE.value)
        try:
            kind = ArtifactKind(kind_raw)
        except ValueError:
            kind = ArtifactKind.NOTE
        return cls(
            artifact_id=str(data.get("artifact_id") or uuid.uuid4().hex[:16]),
            kind=kind,
            title=str(data.get("title") or ""),
            content=str(data.get("content") or ""),
            work_item_id=str(data.get("work_item_id") or ""),
            created_by=str(data.get("created_by") or ""),
            metadata=dict(data.get("metadata") or {}),
            created_at=float(data.get("created_at") or time.time()),
            updated_at=float(data.get("updated_at") or data.get("created_at") or time.time()),
        )
