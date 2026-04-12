"""Arena core — the Arena dataclass and ContextAssembler."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from cortex.arena.enums import (
    ArtifactKind,
    ArenaMode,
    ArenaStatus,
    DiscussionStance,
    DiscussionStatus,
    OrchestrationPolicy,
    ParticipantKind,
    WorkItemStatus,
)
from cortex.arena.memory import LayeredMemoryStore, MemoryEntry
from cortex.arena.models import (
    ArenaArtifact,
    ArenaEvent,
    ArenaMessage,
    ArenaParticipant,
    ArenaTaskState,
    DiscussionSignal,
    WorkItem,
)

logger = logging.getLogger(__name__)

_NON_PERSISTED_EVENT_TYPES = {
    "agent.turn.delta",
    "agent.turn.thinking",
    "orchestrator.turn.assigned",
    "agent.turn.started",
}

@dataclass
class Arena:
    arena_id: str
    title: str = ""
    goal: str = ""
    status: ArenaStatus = ArenaStatus.ACTIVE
    mode: ArenaMode = ArenaMode.DISCUSS
    orchestration_policy: OrchestrationPolicy = OrchestrationPolicy.HANDOFF
    metadata: dict[str, Any] = field(default_factory=dict)
    participants: dict[str, ArenaParticipant] = field(default_factory=dict)
    messages: list[ArenaMessage] = field(default_factory=list)
    events: list[ArenaEvent] = field(default_factory=list)
    work_items: dict[str, WorkItem] = field(default_factory=dict)
    artifacts: dict[str, ArenaArtifact] = field(default_factory=dict)
    discussion_signals: list[DiscussionSignal] = field(default_factory=list)
    task_state: ArenaTaskState = field(default_factory=ArenaTaskState)
    shared_memory: LayeredMemoryStore = field(default_factory=LayeredMemoryStore)
    created_at: float = field(default_factory=time.time)
    last_active: float = field(default_factory=time.time)
    last_speaker_id: str = ""
    last_agent_speaker_id: str = ""
    pending_handoff_target: str = ""
    pending_handoff_summary: str = ""
    pending_handoff_source_id: str = ""
    pending_mentions: list[dict[str, str]] = field(default_factory=list)
    discussion_status: DiscussionStatus = DiscussionStatus.ACTIVE
    termination_reason: str = ""
    moderator_participant_id: str = ""
    pending_moderator_review: bool = False
    _event_lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    _state_lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    _persist_callback: Any = field(default=None, repr=False, compare=False)
    _event_hooks: list = field(default_factory=list, repr=False, compare=False)
    _persisted_event_count: int = field(default=0, repr=False, compare=False)
    _persisted_message_count: int = field(default=0, repr=False, compare=False)

    def touch(self) -> None:
        self.last_active = time.time()

    def set_persist_callback(self, callback) -> None:
        self._persist_callback = callback

    def add_event_hook(self, hook) -> None:
        """Register a callback(event_type, payload) invoked on every append_event."""
        self._event_hooks.append(hook)

    def _persist(self, event_type: str = "") -> None:
        callback = self._persist_callback
        if callback is None:
            return
        try:
            callback(self, event_type)
        except Exception as exc:
            logger.warning("Arena persistence failed for %s: %s", self.arena_id, exc)

    # ── Participants ──

    def add_participant(
        self,
        name: str,
        kind: ParticipantKind,
        role_prompt: str = "",
        model: str = "",
        participant_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ArenaParticipant:
        # Enforce name uniqueness to protect @mention and handoff routing
        name_lower = name.strip().lower()
        for p in self.participants.values():
            if p.name.strip().lower() == name_lower:
                raise ValueError(f"participant name already exists: {name!r}")
        participant = ArenaParticipant(
            participant_id=participant_id or uuid.uuid4().hex[:16],
            name=name,
            kind=kind,
            role_prompt=role_prompt.strip(),
            model=model.strip(),
            metadata=dict(metadata or {}),
        )
        self.participants[participant.participant_id] = participant
        if kind == ParticipantKind.AGENT and participant.metadata.get("moderator"):
            self.moderator_participant_id = participant.participant_id
        self.touch()
        self.append_event("participant.joined", {"participant": participant.to_dict()})
        return participant

    def get_participant(self, participant_id: str) -> ArenaParticipant | None:
        participant = self.participants.get(participant_id)
        if participant:
            participant.touch()
            self.touch()
        return participant

    def find_participant_by_name(self, name: str) -> ArenaParticipant | None:
        name_lower = name.strip().lower()
        for p in self.participants.values():
            if p.name.strip().lower() == name_lower:
                return p
        return None

    def _append_unique(self, bucket: list[str], value: str, max_size: int = 30) -> bool:
        clean = value.strip()
        if not clean or clean in bucket:
            return False
        bucket.append(clean)
        # FIFO eviction: keep the list bounded
        while len(bucket) > max_size:
            bucket.pop(0)
        return True

    def _first_sentence(self, text: str, max_len: int = 220) -> str:
        clean = " ".join((text or "").split())
        if not clean:
            return ""
        # Instead of strict first-sentence which truncates important context,
        # just slice up to max_len to retain as much raw context as possible.
        if len(clean) > max_len:
            return clean[: max_len - 3].rstrip() + "..."
        return clean

    def _extract_known_mentions(self, text: str) -> tuple[list[ArenaParticipant], list[str]]:
        if not self.participants:
            return [], []

        valid: list[tuple[int, ArenaParticipant]] = []
        invalid: list[str] = []
        name_map = {p.name.lower(): p for p in self.participants.values()}

        # O(N) single-pass regex extraction (N = msg length), not dependent on participant count
        for match in re.finditer(r"@([A-Za-z0-9_.\-]+)", text):
            raw = match.group(1)
            lower_name = raw.lower()
            if lower_name in name_map:
                participant = name_map[lower_name]
                if not any(p == participant for _, p in valid):
                    valid.append((match.start(), participant))
            else:
                if raw not in invalid:
                    invalid.append(raw)

        valid.sort(key=lambda item: item[0])
        valid_participants = [participant for _, participant in valid]
        return valid_participants, invalid

    def _set_pending_handoff(self, message: ArenaMessage) -> None:
        target = str(message.metadata.get("handoff_to") or "").strip()
        if not target:
            return
        self.pending_handoff_target = target
        self.pending_handoff_summary = str(message.metadata.get("handoff_summary") or "").strip()
        self.pending_handoff_source_id = message.message_id

    def _set_pending_mentions(self, message: ArenaMessage, participants: list[ArenaParticipant]) -> None:
        if not participants:
            return
        for participant in participants:
            if participant.kind == ParticipantKind.AGENT:
                mention = {
                    "participant_id": participant.participant_id,
                    "participant_name": participant.name,
                    "source_message_id": message.message_id,
                }
                if mention not in self.pending_mentions:
                    self.pending_mentions.append(mention)
                self.append_event(
                    "mention.detected",
                    {
                        "message_id": message.message_id,
                        "participant_id": participant.participant_id,
                        "participant_name": participant.name,
                    },
                )

    def _auto_update_task_state_from_message(
        self,
        participant: ArenaParticipant,
        message: ArenaMessage,
    ) -> None:
        text = message.content.strip()
        if not text:
            return

        changed = False
        if participant.kind == ParticipantKind.USER and not self.task_state.goal:
            self.task_state.goal = self._first_sentence(text)
            changed = True

        questions = re.findall(r"([^!?？]*[?？])", text)
        for question in questions[:2]:
            changed = self._append_unique(self.task_state.open_questions, self._first_sentence(question, 180)) or changed

        if participant.kind == ParticipantKind.AGENT:
            progress_note = f"{participant.name}: {self._first_sentence(text, 180)}"
            changed = self._append_unique(self.task_state.progress, progress_note) or changed

        if changed:
            self.append_event(
                "task_state.auto_updated",
                {
                    "message_id": message.message_id,
                    "task_state": self.task_state.to_dict(),
                },
            )

    def get_moderator(self) -> ArenaParticipant | None:
        if self.moderator_participant_id:
            moderator = self.participants.get(self.moderator_participant_id)
            if moderator and moderator.kind == ParticipantKind.AGENT and not moderator.degraded:
                return moderator
        # Fallback: find any non-degraded agent with moderator metadata
        for participant in self.participants.values():
            if participant.kind != ParticipantKind.AGENT:
                continue
            if participant.degraded:
                continue
            if participant.metadata.get("moderator"):
                self.moderator_participant_id = participant.participant_id
                return participant
        return None

    def mark_participant_silent(
        self,
        participant: ArenaParticipant,
        *,
        cascade_id: str = "",
        reason: str = "empty_output",
    ) -> None:
        degraded_now = participant.mark_silent(reason)
        self.append_event(
            "participant.silent",
            {
                "participant_id": participant.participant_id,
                "participant_name": participant.name,
                "cascade_id": cascade_id,
                "silent_turn_count": participant.silent_turn_count,
                "degraded": participant.degraded,
                "reason": reason,
            },
        )
        if degraded_now:
            self.append_event(
                "participant.degraded",
                {
                    "participant_id": participant.participant_id,
                    "participant_name": participant.name,
                    "cascade_id": cascade_id,
                    "reason": participant.degraded_reason,
                },
            )

    def mark_participant_recovered(
        self,
        participant: ArenaParticipant,
        *,
        reason: str = "successful_turn",
    ) -> None:
        had_health_issue = participant.silent_turn_count > 0 or participant.degraded
        participant.mark_recovered()
        if had_health_issue:
            self.append_event(
                "participant.recovered",
                {
                    "participant_id": participant.participant_id,
                    "participant_name": participant.name,
                    "reason": reason,
                },
            )

    def mark_participant_error(
        self,
        participant: ArenaParticipant,
        *,
        cascade_id: str = "",
        error: str,
    ) -> None:
        participant.mark_error(error)
        self.append_event(
            "participant.error",
            {
                "participant_id": participant.participant_id,
                "participant_name": participant.name,
                "cascade_id": cascade_id,
                "error": error,
            },
        )

    # ── Messages ──

    def append_message(
        self,
        participant: ArenaParticipant,
        content: str,
        kind: str = "message",
        metadata: dict[str, Any] | None = None,
    ) -> ArenaMessage:
        message = ArenaMessage(
            message_id=uuid.uuid4().hex[:16],
            arena_id=self.arena_id,
            participant_id=participant.participant_id,
            participant_name=participant.name,
            kind=kind,
            content=content,
            metadata=dict(metadata or {}),
        )
        with self._state_lock:
            self.messages.append(message)
            participant.touch()
            self.touch()
            self.last_speaker_id = participant.participant_id
            if participant.kind == ParticipantKind.AGENT:
                self.last_agent_speaker_id = participant.participant_id
            if message.handoff_target:
                self._set_pending_handoff(message)
            mentioned_participants, invalid_mentions = self._extract_known_mentions(message.content)
            self._set_pending_mentions(message, mentioned_participants)
            self._auto_update_task_state_from_message(participant, message)
        # Events are emitted outside the state lock (they acquire _event_lock internally)
        for raw in invalid_mentions:
            self.append_event(
                "mention.unresolved",
                {
                    "message_id": message.message_id,
                    "raw_mention": raw,
                },
            )
        self.append_event(
            "message.created",
            {"message": message.to_dict(), "participant": participant.to_dict()},
        )
        return message

    def record_discussion_signal(
        self,
        participant: ArenaParticipant,
        *,
        stance: str = "",
        issue: str = "",
        target: str = "",
        resolution: str = "",
        terminate: str = "",
    ) -> DiscussionSignal | None:
        if not any([stance, issue, target, resolution, terminate]):
            return None

        try:
            parsed_stance = DiscussionStance((stance or "neutral").strip().lower())
        except ValueError:
            parsed_stance = DiscussionStance.NEUTRAL

        signal = DiscussionSignal(
            signal_id=uuid.uuid4().hex[:16],
            participant_id=participant.participant_id,
            participant_name=participant.name,
            stance=parsed_stance,
            issue=issue.strip(),
            target=target.strip(),
            resolution=resolution.strip(),
            terminate=terminate.strip(),
        )
        self.discussion_signals.append(signal)

        if signal.issue and signal.issue not in self.task_state.open_questions:
            if parsed_stance in (DiscussionStance.DISAGREE, DiscussionStance.QUESTION):
                self.task_state.open_questions.append(signal.issue)

        if signal.resolution and signal.resolution not in self.task_state.consensus:
            if parsed_stance in (DiscussionStance.AGREE, DiscussionStance.CONCLUDE, DiscussionStance.PROPOSE):
                self.task_state.consensus.append(signal.resolution)

        moderator = self.get_moderator()
        is_moderator = moderator and moderator.participant_id == participant.participant_id

        if parsed_stance == DiscussionStance.CONCLUDE and not is_moderator:
            parsed_stance = DiscussionStance.PROPOSE
            signal.stance = parsed_stance
            self.append_event(
                "discussion.conclude_downgraded",
                {
                    "participant_id": participant.participant_id,
                    "participant_name": participant.name,
                    "reason": "only_moderator_can_conclude",
                },
            )

        will_conclude = parsed_stance == DiscussionStance.CONCLUDE and is_moderator

        if parsed_stance == DiscussionStance.DISAGREE:
            if moderator and not is_moderator:
                self.pending_moderator_review = True
                self.discussion_status = DiscussionStatus.NEEDS_MODERATOR
                self.pending_handoff_target = moderator.name

        if will_conclude:
            self.conclude_discussion(
                reason=signal.terminate or "agent_concluded",
                resolution=signal.resolution,
            )

        self.append_event(
            "discussion.signal",
            {"signal": signal.to_dict()},
        )
        return signal

    def conclude_discussion(self, reason: str, resolution: str = "") -> None:
        self.discussion_status = DiscussionStatus.CONCLUDED
        self.termination_reason = reason.strip() or "concluded"
        if resolution and resolution not in self.task_state.consensus:
            self.task_state.consensus.append(resolution)
        self.append_event(
            "discussion.concluded",
            {
                "reason": self.termination_reason,
                "resolution": resolution.strip(),
            },
        )

    # ── Shared memory ──

    def add_shared_memory(
        self,
        note: str,
        *,
        tags: list[str] | None = None,
        source_refs: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> MemoryEntry:
        entry = self.shared_memory.add(
            note,
            tags=tags,
            source_refs=source_refs,
            metadata=metadata,
        )
        self.append_event(
            "arena.memory.added",
            {"entry": entry.to_dict()},
        )
        return entry

    def render_shared_memory(self, query: str = "", char_budget: int = 1600) -> str:
        return self.shared_memory.assemble_context(
            query=query,
            char_budget=char_budget,
            tag="arena_shared_memory",
        )


    # ── Work Items & Artifacts ──

    def get_work_item(self, work_item_id: str) -> WorkItem | None:
        return self.work_items.get(work_item_id)

    def add_work_item(
        self,
        title: str,
        *,
        description: str = "",
        assigned_agent_profile_id: str = "",
        depends_on: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        work_item_id: str | None = None,
    ) -> WorkItem:
        deps = [str(item).strip() for item in list(depends_on or []) if str(item).strip()]
        # Validate dependencies exist
        for dep_id in deps:
            if dep_id not in self.work_items:
                raise KeyError(f"dependency work item not found: {dep_id}")
        # DAG cycle detection
        new_id = work_item_id or uuid.uuid4().hex[:16]
        if deps:
            self._detect_cycle(new_id, deps)
        if not deps:
            status = WorkItemStatus.READY
        else:
            if all(self.work_items.get(dep) and self.work_items[dep].status in {WorkItemStatus.COMPLETED, WorkItemStatus.SKIPPED} for dep in deps):
                status = WorkItemStatus.READY
            else:
                status = WorkItemStatus.PENDING
        item = WorkItem(
            work_item_id=new_id,
            title=title.strip(),
            description=description.strip(),
            status=status,
            assigned_agent_profile_id=assigned_agent_profile_id.strip(),
            depends_on=deps,
            metadata=dict(metadata or {}),
        )
        with self._state_lock:
            self.work_items[item.work_item_id] = item
            deferred = self._recompute_ready_items_deferred()
            deferred.extend(self._recompute_status_deferred())
        for evt_type, evt_payload in deferred:
            self.append_event(evt_type, evt_payload)
        self.append_event("work_item.created", {"work_item": item.to_dict()})
        return item

    def update_work_item(
        self,
        work_item_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        status: str | WorkItemStatus | None = None,
        assigned_agent_profile_id: str | None = None,
        depends_on: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> WorkItem:
        with self._state_lock:
            item = self.work_items.get(work_item_id)
            if item is None:
                raise KeyError(f"work item not found: {work_item_id}")
            if title is not None:
                item.title = str(title).strip()
            if description is not None:
                item.description = str(description).strip()
            if assigned_agent_profile_id is not None:
                item.assigned_agent_profile_id = str(assigned_agent_profile_id).strip()
            if depends_on is not None:
                deps = [str(dep).strip() for dep in depends_on if str(dep).strip()]
                for dep_id in deps:
                    if dep_id not in self.work_items and dep_id != work_item_id:
                        raise ValueError(f"dependency work item not found: {dep_id}")
                item.depends_on = deps
            if metadata is not None:
                item.metadata = dict(metadata)
            if status is not None:
                next_status_raw = status.value if isinstance(status, WorkItemStatus) else str(status).strip()
                try:
                    new_status = WorkItemStatus(next_status_raw)
                except ValueError as exc:
                    raise ValueError(f"invalid work item status: {next_status_raw}") from exc
                
                # FSM Enforcement: Prevent transitioning backwards out of terminal states
                # FAILED and CANCELLED are excluded here to allow recovery/retries
                _TERMINAL = {WorkItemStatus.COMPLETED, WorkItemStatus.SKIPPED}
                if item.status in _TERMINAL and new_status not in _TERMINAL:
                    raise ValueError(f"invalid state transition: from terminal {item.status.value} to {new_status.value}")
                if item.status == WorkItemStatus.PENDING and new_status in {WorkItemStatus.COMPLETED, WorkItemStatus.SKIPPED}:
                    raise ValueError(f"invalid state transition: direct from pending to {new_status.value}")
                
                item.status = new_status
            item.updated_at = time.time()
            deferred = self._recompute_ready_items_deferred()
            deferred.extend(self._recompute_status_deferred())
        for evt_type, evt_payload in deferred:
            self.append_event(evt_type, evt_payload)
        self.append_event("work_item.updated", {"work_item": item.to_dict()})
        return item

    def add_artifact(
        self,
        *,
        kind: str | ArtifactKind,
        title: str,
        content: str,
        work_item_id: str = "",
        created_by: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> ArenaArtifact:
        kind_raw = kind.value if isinstance(kind, ArtifactKind) else str(kind).strip()
        try:
            parsed_kind = ArtifactKind(kind_raw)
        except ValueError as exc:
            raise ValueError(f"invalid artifact kind: {kind_raw}") from exc
        artifact = ArenaArtifact(
            artifact_id=uuid.uuid4().hex[:16],
            kind=parsed_kind,
            title=title.strip(),
            content=content,
            work_item_id=work_item_id.strip(),
            created_by=created_by.strip(),
            metadata=dict(metadata or {}),
        )
        self.artifacts[artifact.artifact_id] = artifact
        if artifact.work_item_id and artifact.work_item_id in self.work_items:
            item = self.work_items[artifact.work_item_id]
            if artifact.artifact_id not in item.artifact_ids:
                item.artifact_ids.append(artifact.artifact_id)
                item.updated_at = time.time()
        elif artifact.work_item_id:
            logger.warning(
                "Artifact '%s' references non-existent work_item_id '%s' — "
                "dangling reference stored but not linked (possible hallucination)",
                artifact.artifact_id, artifact.work_item_id,
            )
        self.touch()
        self.append_event("artifact.created", {"artifact": artifact.to_dict()})
        return artifact

    def _recompute_ready_items_deferred(self) -> list[tuple[str, dict[str, Any]]]:
        """Recompute PENDING/READY status based on dependency states.

        Returns a list of (event_type, payload) tuples to be emitted
        AFTER the caller releases _state_lock, preventing external hooks
        from running while the lock is held.

        Also implements *failure propagation*: if any dependency is
        FAILED or CANCELLED, the dependent item is moved to BLOCKED
        to prevent deadlocked (zombie) sub-graphs.
        """
        changed: list[dict[str, Any]] = []
        _TERMINAL_FAILURES = {WorkItemStatus.FAILED, WorkItemStatus.CANCELLED}
        _SATISFIED = {WorkItemStatus.COMPLETED, WorkItemStatus.SKIPPED}
        for item in self.work_items.values():
            # Include PENDING, READY, and auto-BLOCKED items (those with deps) for re-evaluation
            if item.status == WorkItemStatus.BLOCKED and item.depends_on:
                pass  # eligible for re-evaluation
            elif item.status not in {WorkItemStatus.PENDING, WorkItemStatus.READY}:
                continue
            # Failure propagation: if any dependency failed, block this item
            any_dep_failed = any(
                dep_id in self.work_items
                and self.work_items[dep_id].status in _TERMINAL_FAILURES
                for dep_id in item.depends_on
            )
            if any_dep_failed:
                if item.status != WorkItemStatus.BLOCKED:
                    item.status = WorkItemStatus.BLOCKED
                    item.updated_at = time.time()
                    changed.append(item.to_dict())
                continue
            deps_complete = all(
                dep_id in self.work_items and self.work_items[dep_id].status in _SATISFIED
                for dep_id in item.depends_on
            )
            next_status = WorkItemStatus.READY if deps_complete else WorkItemStatus.PENDING
            if item.status != next_status:
                item.status = next_status
                item.updated_at = time.time()
                changed.append(item.to_dict())
        if changed:
            return [("work_item.dependencies.resolved", {"items": changed})]
        return []

    def _detect_cycle(self, new_id: str, new_deps: list[str]) -> None:
        """Raise ValueError if adding new_id with new_deps would create a DAG cycle."""
        from collections import deque
        visited: set[str] = set()
        queue: deque[str] = deque(new_deps)
        while queue:
            current = queue.popleft()
            if current == new_id:
                raise ValueError(
                    f"Adding work item '{new_id}' with dependencies {new_deps} "
                    f"would create a cycle in the DAG"
                )
            if current in visited:
                continue
            visited.add(current)
            dep_item = self.work_items.get(current)
            if dep_item:
                queue.extend(dep_item.depends_on)

    def get_ready_work_items(self) -> list[WorkItem]:
        """Return all work items with status READY (all dependencies met)."""
        return [
            item for item in self.work_items.values()
            if item.status == WorkItemStatus.READY
        ]

    def _recompute_status_deferred(self) -> list[tuple[str, dict[str, Any]]]:
        """Recompute arena status from work items, returning deferred events."""
        next_status = self._derive_status()
        if next_status == self.status:
            self.touch()
            return []
        previous = self.status
        self.status = next_status
        self.touch()
        return [
            ("arena.status.updated",
             {"previous_status": previous.value, "status": next_status.value}),
        ]

    def _derive_status(self) -> ArenaStatus:
        if not self.work_items:
            return self.status if self.status != ArenaStatus.CANCELLED else ArenaStatus.CANCELLED
        statuses = [item.status for item in self.work_items.values()]
        if all(status == WorkItemStatus.CANCELLED for status in statuses):
            return ArenaStatus.CANCELLED
        if all(status in {WorkItemStatus.COMPLETED, WorkItemStatus.CANCELLED, WorkItemStatus.SKIPPED} for status in statuses):
            return ArenaStatus.COMPLETED
        if any(status == WorkItemStatus.BLOCKED for status in statuses):
            return ArenaStatus.BLOCKED
        if any(status == WorkItemStatus.REVIEW for status in statuses):
            return ArenaStatus.REVIEW
        if any(status == WorkItemStatus.IN_PROGRESS for status in statuses):
            return ArenaStatus.ACTIVE
        if any(status == WorkItemStatus.FAILED for status in statuses) and not any(
            status in {WorkItemStatus.IN_PROGRESS, WorkItemStatus.REVIEW}
            for status in statuses
        ):
            return ArenaStatus.FAILED
        if any(status in {WorkItemStatus.READY, WorkItemStatus.PENDING} for status in statuses):
            return ArenaStatus.ACTIVE
        return ArenaStatus.QUEUED

    def detail_lookup(self, ref_ids: list[str]) -> list[dict[str, Any]]:
        entry_map = {entry.entry_id: entry for entry in self.shared_memory.entries}
        digest_map = {digest.digest_id: digest for digest in self.shared_memory.digests}
        details: list[dict[str, Any]] = []
        for ref_id in ref_ids:
            if ref_id in entry_map:
                details.append({"kind": "entry", **entry_map[ref_id].to_dict()})
            elif ref_id in digest_map:
                details.append({"kind": "digest", **digest_map[ref_id].to_dict()})
        return details

    def discussion_state(self) -> dict[str, Any]:
        return {
            "status": self.discussion_status.value,
            "termination_reason": self.termination_reason,
            "moderator_participant_id": self.moderator_participant_id,
            "pending_moderator_review": self.pending_moderator_review,
            "pending_handoff_target": self.pending_handoff_target,
            "pending_mention_target": self.pending_mentions[0]["participant_id"] if self.pending_mentions else "",
            "pending_mention_targets": [
                mention["participant_id"] for mention in self.pending_mentions
            ],
            "signal_count": len(self.discussion_signals),
            "degraded_participant_count": sum(
                1 for participant in self.participants.values()
                if participant.kind == ParticipantKind.AGENT and participant.degraded
            ),
        }

    # ── Events ──

    def append_event(self, event_type: str, payload: dict[str, Any]) -> ArenaEvent:
        event = ArenaEvent(
            event_id=uuid.uuid4().hex[:16],
            arena_id=self.arena_id,
            event_type=event_type,
            payload=payload,
        )
        with self._event_lock:
            self.events.append(event)
            self.touch()
        self._persist(event_type)
        for hook in self._event_hooks:
            try:
                hook(event_type, event.payload)
            except Exception as exc:
                logger.warning("Arena event hook error for %s: %s", self.arena_id, exc)
        return event

    def get_events_since(self, start_index: int = 0) -> tuple[list[ArenaEvent], int]:
        with self._event_lock:
            batch = self.events[start_index:]
            next_index = start_index + len(batch)
            return batch, next_index

    async def aiter_events(
        self,
        start_index: int = 0,
        poll_interval: float = 0.25,
    ):
        idx = start_index
        _TERMINAL = {DiscussionStatus.CONCLUDED}
        while True:
            batch, idx = self.get_events_since(idx)
            for event in batch:
                yield event
            # Stop polling when discussion has concluded
            if self.discussion_status in _TERMINAL:
                return
            await asyncio.sleep(poll_interval)

    # ── Transcript ──

    def transcript(self, limit: int = 20) -> str:
        recent = self.messages[-limit:]
        if not recent:
            return "(no messages yet)"
        lines: list[str] = []
        for message in recent:
            lines.append(f"[{message.participant_name}] {message.content}")
        return "\n".join(lines)

    def transcript_markdown(self) -> str:
        lines = [
            f"# {self.title or f'Group Chat {self.arena_id[:8]}'}",
            "",
            f"- Arena ID: `{self.arena_id}`",
            f"- Status: `{self.discussion_status.value}`",
            f"- Policy: `{self.orchestration_policy.value}`",
            "",
            "## Participants",
        ]
        if self.participants:
            for participant in self.participants.values():
                role = f" - {participant.role_prompt}" if participant.role_prompt else ""
                lines.append(f"- {participant.name} ({participant.kind.value}){role}")
        else:
            lines.append("- None")
        lines.extend(["", "## Messages"])
        if self.messages:
            for message in self.messages:
                lines.extend(
                    [
                        f"### {message.participant_name}",
                        "",
                        message.content or "(empty)",
                        "",
                    ]
                )
        else:
            lines.append("_No messages yet._")
        lines.append("")
        return "\n".join(lines)

    def persisted_events(self) -> list[ArenaEvent]:
        return [
            event for event in self.events
            if event.event_type not in _NON_PERSISTED_EVENT_TYPES
        ]

    # ── Serialization ──

    def to_summary(self) -> dict[str, Any]:
        return {
            "arena_id": self.arena_id,
            "title": self.title or f"Arena {self.arena_id[:8]}",
            "goal": self.goal,
            "status": self.status.value,
            "mode": self.mode.value,
            "orchestration_policy": self.orchestration_policy.value,
            "participant_count": len(self.participants),
            "message_count": len(self.messages),
            "event_count": len(self.events),
            "work_item_count": len(self.work_items),
            "artifact_count": len(self.artifacts),
            "task_state": self.task_state.to_dict(),
            "discussion_state": self.discussion_state(),
            "created_at": self.created_at,
            "last_active": self.last_active,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.to_summary(),
            "metadata": self.metadata,
            "shared_memory": self.shared_memory.to_dict(),
            "participants": [p.to_dict() for p in self.participants.values()],
            "messages": [m.to_dict() for m in self.messages],
            "discussion_signals": [signal.to_dict() for signal in self.discussion_signals],
            "work_items": [item.to_dict() for item in self.work_items.values()],
            "artifacts": [artifact.to_dict() for artifact in self.artifacts.values()],
        }

    def to_persisted_dict(self) -> dict[str, Any]:
        return {
            "arena_id": self.arena_id,
            "title": self.title,
            "goal": self.goal,
            "status": self.status.value,
            "mode": self.mode.value,
            "orchestration_policy": self.orchestration_policy.value,
            "metadata": dict(self.metadata),
            "participants": [p.to_persisted_dict() for p in self.participants.values()],
            # messages and events are persisted separately in .jsonl files
            "work_items": [item.to_dict() for item in self.work_items.values()],
            "artifacts": [artifact.to_dict() for artifact in self.artifacts.values()],
            "discussion_signals": [signal.to_dict() for signal in self.discussion_signals],
            "task_state": self.task_state.to_dict(),
            "shared_memory": self.shared_memory.to_dict(),
            "created_at": self.created_at,
            "last_active": self.last_active,
            "last_speaker_id": self.last_speaker_id,
            "last_agent_speaker_id": self.last_agent_speaker_id,
            "pending_handoff_target": self.pending_handoff_target,
            "pending_handoff_summary": self.pending_handoff_summary,
            "pending_handoff_source_id": self.pending_handoff_source_id,
            "pending_mentions": [dict(item) for item in self.pending_mentions],
            "discussion_status": self.discussion_status.value,
            "termination_reason": self.termination_reason,
            "moderator_participant_id": self.moderator_participant_id,
            "pending_moderator_review": self.pending_moderator_review,
        }

    @classmethod
    def from_persisted_dict(cls, data: dict[str, Any]) -> Arena:
        mode_raw = str(data.get("mode") or ArenaMode.DISCUSS.value)
        policy_raw = str(data.get("orchestration_policy") or OrchestrationPolicy.HANDOFF.value)
        status_raw = str(data.get("discussion_status") or DiscussionStatus.ACTIVE.value)
        try:
            mode = ArenaMode(mode_raw)
        except ValueError:
            mode = ArenaMode.DISCUSS
        try:
            policy = OrchestrationPolicy(policy_raw)
        except ValueError:
            policy = OrchestrationPolicy.HANDOFF
        try:
            status = DiscussionStatus(status_raw)
        except ValueError:
            status = DiscussionStatus.ACTIVE
        
        arena_status_raw = str(data.get("status") or ArenaStatus.ACTIVE.value)
        try:
            arena_status = ArenaStatus(arena_status_raw)
        except ValueError:
            arena_status = ArenaStatus.ACTIVE

        arena = cls(
            arena_id=str(data.get("arena_id") or uuid.uuid4().hex[:16]),
            title=str(data.get("title") or ""),
            goal=str(data.get("goal") or ""),
            status=arena_status,
            mode=mode,
            orchestration_policy=policy,
            metadata=dict(data.get("metadata") or {}),
            task_state=ArenaTaskState.from_dict(dict(data.get("task_state") or {})),
            shared_memory=LayeredMemoryStore.from_dict(dict(data.get("shared_memory") or {})),
            created_at=float(data.get("created_at") or time.time()),
            last_active=float(data.get("last_active") or time.time()),
            last_speaker_id=str(data.get("last_speaker_id") or ""),
            last_agent_speaker_id=str(data.get("last_agent_speaker_id") or ""),
            pending_handoff_target=str(data.get("pending_handoff_target") or ""),
            pending_handoff_summary=str(data.get("pending_handoff_summary") or ""),
            pending_handoff_source_id=str(data.get("pending_handoff_source_id") or ""),
            pending_mentions=[
                dict(item) for item in list(data.get("pending_mentions") or [])
                if isinstance(item, dict)
            ],
            discussion_status=status,
            termination_reason=str(data.get("termination_reason") or ""),
            moderator_participant_id=str(data.get("moderator_participant_id") or ""),
            pending_moderator_review=bool(data.get("pending_moderator_review")),
        )
        arena.participants = {}
        for item in list(data.get("participants") or []):
            if not isinstance(item, dict):
                continue
            participant = ArenaParticipant.from_persisted_dict(item)
            arena.participants[participant.participant_id] = participant
        arena.messages = [
            ArenaMessage.from_dict(item)
            for item in list(data.get("messages") or [])
            if isinstance(item, dict)
        ]
        arena.events = [
            ArenaEvent.from_dict(item)
            for item in list(data.get("events") or [])
            if isinstance(item, dict)
        ]
        arena.discussion_signals = [
            DiscussionSignal.from_dict(item)
            for item in list(data.get("discussion_signals") or [])
            if isinstance(item, dict)
        ]
        
        for item in list(data.get("work_items") or []):
            if not isinstance(item, dict):
                continue
            work_item = WorkItem.from_dict(item)
            arena.work_items[work_item.work_item_id] = work_item
            
        for item in list(data.get("artifacts") or []):
            if not isinstance(item, dict):
                continue
            artifact = ArenaArtifact.from_dict(item)
            arena.artifacts[artifact.artifact_id] = artifact

        # Recompute DAG status from restored state for consistency
        try:
            deferred = arena._recompute_ready_items_deferred()
            deferred.extend(arena._recompute_status_deferred())
            # Don't emit events for restore — these are reconciliation-only
        except Exception as exc:
            logger.warning("DAG recompute on restore failed for %s: %s", arena.arena_id, exc)
            
        return arena


@dataclass
class ContextAssembler:
    """Build the prompt working set from task state, transcript, and layered memory."""
    transcript_limit: int = 20
    room_memory_budget: int = 1600
    participant_memory_budget: int = 1200

    def query_text(self, arena: Arena, participant: ArenaParticipant) -> str:
        transcript = arena.transcript(limit=self.transcript_limit)
        return "\n".join(
            part for part in [
                arena.task_state.query_text(),
                transcript,
                participant.name,
                participant.role_prompt,
            ]
            if part
        )

    def build_sections(self, arena: Arena, participant: ArenaParticipant) -> list[str]:
        query = self.query_text(arena, participant)
        sections: list[str] = []
        shared = arena.render_shared_memory(query=query, char_budget=self.room_memory_budget)
        if shared:
            sections.append(shared)
        personal = participant.memory.render(
            query=query,
            char_budget=self.participant_memory_budget,
        )
        if personal:
            sections.append(personal)
        return sections
