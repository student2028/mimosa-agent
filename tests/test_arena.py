"""
Tests for cortex.arena — Arena, ArenaManager, participants, messages, orchestration.

Covers:
  - Arena lifecycle: create, participant management, messaging
  - Discussion management: signals, conclude, reopen
  - Work items & artifacts
  - Memory (layered + shared)
  - ArenaManager: CRUD, persistence, eviction
  - Task state management
"""

import json
import os
import tempfile
import time
import threading
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cortex.arena import (
    Arena,
    ArenaManager,
    ArenaMessage,
    ArenaEvent,
    ArenaParticipant,
    ArenaMode,
    ArenaStatus,
    ArenaTaskState,
    ArtifactKind,
    DiscussionSignal,
    DiscussionStance,
    DiscussionStatus,
    LayeredMemoryStore,
    OrchestrationPolicy,
    ParticipantKind,
    ParticipantMemory,
    WorkItem,
    WorkItemStatus,
    get_arena_manager,
)


# ── Arena Core ──

class TestArena:
    """Tests for the Arena data structure."""

    def _make_arena(self, **kwargs):
        return Arena(
            arena_id="test_arena_001",
            title="Test Arena",
            **kwargs,
        )

    def test_create_arena(self):
        arena = self._make_arena()
        assert arena.arena_id == "test_arena_001"
        assert arena.title == "Test Arena"
        assert arena.status == ArenaStatus.ACTIVE
        assert arena.mode == ArenaMode.DISCUSS

    def test_add_participant(self):
        arena = self._make_arena()
        p = arena.add_participant("Alice", ParticipantKind.AGENT, role_prompt="You are Alice")
        assert p.name == "Alice"
        assert p.kind == ParticipantKind.AGENT
        assert p.participant_id in arena.participants

    def test_add_duplicate_participant_name_raises(self):
        arena = self._make_arena()
        arena.add_participant("Alice", ParticipantKind.AGENT)
        with pytest.raises(ValueError, match="already exists"):
            arena.add_participant("Alice", ParticipantKind.AGENT)

    def test_add_duplicate_name_case_insensitive(self):
        arena = self._make_arena()
        arena.add_participant("Alice", ParticipantKind.AGENT)
        with pytest.raises(ValueError, match="already exists"):
            arena.add_participant("alice", ParticipantKind.AGENT)

    def test_get_participant(self):
        arena = self._make_arena()
        p = arena.add_participant("Bob", ParticipantKind.USER)
        retrieved = arena.get_participant(p.participant_id)
        assert retrieved is not None
        assert retrieved.name == "Bob"

    def test_get_nonexistent_participant(self):
        arena = self._make_arena()
        assert arena.get_participant("nonexistent") is None

    def test_find_participant_by_name(self):
        arena = self._make_arena()
        arena.add_participant("Charlie", ParticipantKind.AGENT)
        found = arena.find_participant_by_name("Charlie")
        assert found is not None
        assert found.name == "Charlie"

    def test_find_participant_by_name_case_insensitive(self):
        arena = self._make_arena()
        arena.add_participant("Charlie", ParticipantKind.AGENT)
        found = arena.find_participant_by_name("charlie")
        assert found is not None

    def test_find_nonexistent_participant_by_name(self):
        arena = self._make_arena()
        assert arena.find_participant_by_name("Nobody") is None

    def test_append_message(self):
        arena = self._make_arena()
        p = arena.add_participant("Alice", ParticipantKind.AGENT)
        msg = arena.append_message(p, "Hello world!")
        assert msg.content == "Hello world!"
        assert msg.participant_id == p.participant_id
        assert len(arena.messages) == 1

    def test_append_event(self):
        arena = self._make_arena()
        arena.append_event("test.event", {"key": "value"})
        assert len(arena.events) >= 1

    def test_to_summary(self):
        arena = self._make_arena()
        arena.add_participant("Alice", ParticipantKind.AGENT)
        summary = arena.to_summary()
        assert summary["arena_id"] == "test_arena_001"
        assert summary["title"] == "Test Arena"
        assert "participant_count" in summary

    def test_touch_updates_timestamp(self):
        arena = self._make_arena()
        before = arena.last_active
        time.sleep(0.01)
        arena.touch()
        assert arena.last_active >= before

    def test_moderator_auto_assigned(self):
        arena = self._make_arena()
        p = arena.add_participant(
            "Moderator",
            ParticipantKind.AGENT,
            metadata={"moderator": True},
        )
        assert arena.moderator_participant_id == p.participant_id


class TestDiscussion:
    """Tests for discussion management."""

    def _make_arena_with_participants(self):
        arena = Arena(arena_id="disc_test", title="Discussion Test")
        alice = arena.add_participant("Alice", ParticipantKind.AGENT)
        bob = arena.add_participant("Bob", ParticipantKind.AGENT)
        return arena, alice, bob

    def test_conclude_discussion(self):
        arena, alice, bob = self._make_arena_with_participants()
        arena.conclude_discussion(reason="consensus", resolution="We agree")
        assert arena.discussion_status == DiscussionStatus.CONCLUDED

    def test_discussion_state(self):
        arena, alice, bob = self._make_arena_with_participants()
        state = arena.discussion_state()
        assert isinstance(state, dict)
        assert "status" in state


class TestWorkItems:
    """Tests for work item management."""

    def _make_arena(self):
        return Arena(arena_id="wi_test", title="Work Items Test")

    def test_add_work_item(self):
        arena = self._make_arena()
        item = arena.add_work_item(
            title="Task 1",
            description="Description of task 1",
        )
        assert item.title == "Task 1"
        assert item.status in (WorkItemStatus.PENDING, WorkItemStatus.READY)
        assert item.work_item_id in arena.work_items

    def test_update_work_item(self):
        arena = self._make_arena()
        item = arena.add_work_item(title="Original Title")
        updated = arena.update_work_item(
            item.work_item_id,
            title="Updated Title",
            status="in_progress",
        )
        assert updated.title == "Updated Title"
        assert updated.status == WorkItemStatus.IN_PROGRESS

    def test_update_nonexistent_work_item_raises(self):
        arena = self._make_arena()
        with pytest.raises(KeyError):
            arena.update_work_item("nonexistent", title="nope")

    def test_get_work_item(self):
        arena = self._make_arena()
        item = arena.add_work_item(title="Get Me")
        retrieved = arena.get_work_item(item.work_item_id)
        assert retrieved is not None
        assert retrieved.title == "Get Me"

    def test_work_item_dependencies(self):
        arena = self._make_arena()
        item1 = arena.add_work_item(title="First")
        item2 = arena.add_work_item(
            title="Second",
            depends_on=[item1.work_item_id],
        )
        assert item1.work_item_id in item2.depends_on

    def test_add_artifact(self):
        arena = self._make_arena()
        artifact = arena.add_artifact(
            kind="note",
            title="My Artifact",
            content="Artifact content",
        )
        assert artifact.title == "My Artifact"
        assert artifact.artifact_id in arena.artifacts


class TestArenaTaskState:
    """Tests for arena task state management."""

    def test_empty_task_state(self):
        ts = ArenaTaskState()
        assert ts.is_empty()
        assert ts.render() == ""

    def test_task_state_with_goal(self):
        ts = ArenaTaskState(goal="Build a web app")
        assert not ts.is_empty()
        rendered = ts.render()
        assert "Build a web app" in rendered
        assert "<task_state>" in rendered

    def test_task_state_progress(self):
        ts = ArenaTaskState(
            goal="Test",
            progress=["Step 1 done", "Step 2 done"],
        )
        rendered = ts.render()
        assert "Step 1 done" in rendered

    def test_task_state_to_dict(self):
        ts = ArenaTaskState(goal="G", progress=["P1"])
        d = ts.to_dict()
        assert d["goal"] == "G"
        assert "P1" in d["progress"]

    def test_task_state_from_dict(self):
        ts = ArenaTaskState.from_dict({
            "goal": "Restored goal",
            "progress": ["Done step"],
            "consensus": [],
            "open_questions": ["Q1?"],
        })
        assert ts.goal == "Restored goal"
        assert "Q1?" in ts.open_questions

    def test_query_text(self):
        ts = ArenaTaskState(goal="Goal", progress=["P"], consensus=["C"])
        qt = ts.query_text()
        assert "Goal" in qt
        assert "P" in qt


# ── Data Object Tests ──

class TestArenaMessage:
    def test_to_dict(self):
        msg = ArenaMessage(
            message_id="m1",
            arena_id="a1",
            participant_id="p1",
            participant_name="Alice",
            kind="message",
            content="Hello",
        )
        d = msg.to_dict()
        assert d["message_id"] == "m1"
        assert d["content"] == "Hello"

    def test_from_dict(self):
        msg = ArenaMessage.from_dict({
            "message_id": "m2",
            "arena_id": "a1",
            "participant_id": "p1",
            "participant_name": "Bob",
            "kind": "message",
            "content": "World",
        })
        assert msg.participant_name == "Bob"

    def test_handoff_target(self):
        msg = ArenaMessage(
            message_id="m3",
            arena_id="a1",
            participant_id="p1",
            participant_name="Alice",
            kind="handoff",
            content="Passing to Bob",
            metadata={"handoff_to": "Bob"},
        )
        assert msg.handoff_target == "Bob"


class TestArenaEvent:
    def test_to_dict(self):
        event = ArenaEvent(
            event_id="e1",
            arena_id="a1",
            event_type="message.created",
            payload={"msg_id": "m1"},
        )
        d = event.to_dict()
        assert d["event_type"] == "message.created"

    def test_from_dict(self):
        event = ArenaEvent.from_dict({
            "event_id": "e2",
            "arena_id": "a1",
            "event_type": "participant.joined",
            "payload": {},
        })
        assert event.event_type == "participant.joined"


class TestArenaParticipant:
    def test_mark_silent(self):
        p = ArenaParticipant(
            participant_id="p1",
            name="Alice",
            kind=ParticipantKind.AGENT,
        )
        assert p.silent_turn_count == 0
        degraded = p.mark_silent("no output")
        assert p.silent_turn_count == 1
        # Default threshold is 2, so first silent shouldn't degrade
        assert not degraded
        degraded = p.mark_silent("no output again")
        assert degraded
        assert p.degraded

    def test_mark_recovered(self):
        p = ArenaParticipant(
            participant_id="p1",
            name="Alice",
            kind=ParticipantKind.AGENT,
        )
        p.mark_silent("err")
        p.mark_silent("err")
        assert p.degraded
        p.mark_recovered()
        assert not p.degraded
        assert p.silent_turn_count == 0

    def test_to_persisted_dict_and_back(self):
        p = ArenaParticipant(
            participant_id="p1",
            name="Alice",
            kind=ParticipantKind.AGENT,
            role_prompt="You are Alice",
            model="gpt-5",
        )
        p.memory.add("Alice knows Python")
        d = p.to_persisted_dict()
        restored = ArenaParticipant.from_persisted_dict(d)
        assert restored.name == "Alice"
        assert restored.kind == ParticipantKind.AGENT
        assert len(restored.memory.to_list()) == 1

    def test_custom_silence_threshold(self):
        p = ArenaParticipant(
            participant_id="p1",
            name="Bot",
            kind=ParticipantKind.AGENT,
            metadata={"silence_threshold": 5},
        )
        assert p.silence_threshold == 5
        for _ in range(4):
            assert not p.mark_silent("silence")
        assert p.mark_silent("final silence")


class TestDiscussionSignal:
    def test_to_dict(self):
        signal = DiscussionSignal(
            signal_id="s1",
            participant_id="p1",
            participant_name="Alice",
            stance=DiscussionStance.AGREE,
            issue="We should use Python",
        )
        d = signal.to_dict()
        assert d["stance"] == "agree"
        assert d["issue"] == "We should use Python"

    def test_from_dict(self):
        signal = DiscussionSignal.from_dict({
            "signal_id": "s2",
            "participant_id": "p2",
            "participant_name": "Bob",
            "stance": "disagree",
        })
        assert signal.stance == DiscussionStance.DISAGREE

    def test_from_dict_invalid_stance_defaults(self):
        signal = DiscussionSignal.from_dict({
            "signal_id": "s3",
            "participant_id": "p3",
            "participant_name": "Charlie",
            "stance": "invalid_stance",
        })
        assert signal.stance == DiscussionStance.NEUTRAL


class TestWorkItem:
    def test_to_dict(self):
        item = WorkItem(
            work_item_id="wi1",
            title="Implement feature",
            description="Build the login flow",
            status=WorkItemStatus.IN_PROGRESS,
        )
        d = item.to_dict()
        assert d["title"] == "Implement feature"
        assert d["status"] == "in_progress"

    def test_from_dict(self):
        item = WorkItem.from_dict({
            "work_item_id": "wi2",
            "title": "Write tests",
            "status": "completed",
        })
        assert item.status == WorkItemStatus.COMPLETED

    def test_from_dict_invalid_status_defaults(self):
        item = WorkItem.from_dict({
            "title": "Unknown status",
            "status": "notavalidstatus",
        })
        assert item.status == WorkItemStatus.PENDING


# ── ArenaManager Tests ──

class TestArenaManager:
    """Tests for ArenaManager CRUD and persistence."""

    @pytest.fixture
    def manager(self, tmp_path):
        return ArenaManager(storage_dir=str(tmp_path / "arenas"))

    def test_create_arena(self, manager):
        arena = manager.create_arena(title="New Arena")
        assert arena.title == "New Arena"
        assert arena.arena_id

    def test_get_arena(self, manager):
        arena = manager.create_arena(title="Get Test")
        retrieved = manager.get_arena(arena.arena_id)
        assert retrieved is not None
        assert retrieved.title == "Get Test"

    def test_get_nonexistent_arena(self, manager):
        assert manager.get_arena("nonexistent") is None

    def test_list_arenas(self, manager):
        manager.create_arena(title="Arena 1")
        manager.create_arena(title="Arena 2")
        listing = manager.list_arenas()
        assert len(listing) == 2

    def test_delete_arena(self, manager):
        arena = manager.create_arena(title="To Delete")
        result = manager.delete_arena(arena.arena_id)
        assert result is True
        assert manager.get_arena(arena.arena_id) is None

    def test_delete_nonexistent(self, manager):
        assert manager.delete_arena("nonexistent") is False

    def test_create_with_mode_and_policy(self, manager):
        arena = manager.create_arena(
            title="Dev Arena",
            mode=ArenaMode.DEVELOP,
            orchestration_policy=OrchestrationPolicy.ROUND_ROBIN,
        )
        assert arena.mode == ArenaMode.DEVELOP
        assert arena.orchestration_policy == OrchestrationPolicy.ROUND_ROBIN

    def test_create_with_task_goal(self, manager):
        arena = manager.create_arena(
            title="Task Arena",
            task_goal="Build a REST API",
        )
        assert arena.task_state.goal == "Build a REST API"

    def test_eviction(self):
        """Max arenas evicts oldest."""
        manager = ArenaManager(max_arenas=3)
        a1 = manager.create_arena(title="Old 1")
        time.sleep(0.01)
        a2 = manager.create_arena(title="Old 2")
        time.sleep(0.01)
        a3 = manager.create_arena(title="Old 3")
        time.sleep(0.01)
        a4 = manager.create_arena(title="New")
        listing = manager.list_arenas()
        assert len(listing) == 3
        arena_ids = {a["arena_id"] for a in listing}
        # Oldest should be evicted
        assert a1.arena_id not in arena_ids

    def test_persistence_roundtrip(self, tmp_path):
        """Create, persist, then restore from disk."""
        storage_dir = str(tmp_path / "arenas_persist")
        mgr1 = ArenaManager(storage_dir=storage_dir)
        arena = mgr1.create_arena(title="Persistent Arena")
        p = arena.add_participant("Alice", ParticipantKind.AGENT)
        arena.append_message(p, "Hello from Alice!")
        arena.add_work_item(title="Task A")
        # Force flush
        mgr1.flush_pending()

        # Create new manager pointing to same dir
        mgr2 = ArenaManager(storage_dir=storage_dir)
        restored = mgr2.get_arena(arena.arena_id)
        assert restored is not None
        assert restored.title == "Persistent Arena"
        assert len(restored.participants) >= 1
        assert len(restored.messages) >= 1

    def test_flush_pending(self, manager):
        """flush_pending should not crash even with no pending writes."""
        manager.flush_pending()

    def test_concurrent_create(self, manager):
        """Concurrent creation should not crash."""
        errors = []

        def creator(idx):
            try:
                manager.create_arena(title=f"Arena {idx}")
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=creator, args=(i,)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert len(manager.list_arenas()) == 5


# ── Shared Memory Tests ──

class TestArenaSharedMemory:
    def test_add_shared_memory(self):
        arena = Arena(arena_id="sm_test", title="Shared Memory Test")
        entry = arena.add_shared_memory("Important shared fact")
        assert entry.content == "Important shared fact"
        assert len(arena.shared_memory.entries) == 1

    def test_add_shared_memory_with_tags(self):
        arena = Arena(arena_id="sm_test2", title="Tags Test")
        entry = arena.add_shared_memory(
            "Tagged fact",
            tags=["important", "consensus"],
        )
        assert "important" in entry.tags

    def test_shared_memory_search(self):
        arena = Arena(arena_id="sm_search", title="Search Test")
        arena.add_shared_memory("Python is great for data science")
        arena.add_shared_memory("JavaScript for web development")
        hits = arena.shared_memory.search("Python data")
        assert len(hits) > 0
