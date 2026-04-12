"""Arena enums — all enum definitions for the arena subsystem."""

from enum import Enum


class ParticipantKind(str, Enum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"


class ArenaMode(str, Enum):
    DISCUSS = "discuss"
    DEVELOP = "develop"


class OrchestrationPolicy(str, Enum):
    HANDOFF = "handoff"
    ROUND_ROBIN = "round_robin"
    MANUAL = "manual"


class DiscussionStance(str, Enum):
    NEUTRAL = "neutral"
    AGREE = "agree"
    DISAGREE = "disagree"
    QUESTION = "question"
    PROPOSE = "propose"
    CONCLUDE = "conclude"


class DiscussionStatus(str, Enum):
    ACTIVE = "active"
    NEEDS_MODERATOR = "needs_moderator"
    CONCLUDED = "concluded"


class WorkItemStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    REVIEW = "review"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ArtifactKind(str, Enum):
    NOTE = "note"
    PLAN = "plan"
    REPORT = "report"
    PATCH = "patch"
    EVIDENCE = "evidence"
    DECISION = "decision"


class ArenaStatus(str, Enum):
    QUEUED = "queued"
    ACTIVE = "active"
    BLOCKED = "blocked"
    REVIEW = "review"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
