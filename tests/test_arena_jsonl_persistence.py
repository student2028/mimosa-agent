"""
Comprehensive tests for JSONL-based persistence of messages and events.

Tests cover:
  1. Disk round-trip: messages + events survive persist → reload
  2. Incremental append: new data appended, old data preserved
  3. Backward compatibility: old arena.json with embedded messages/events
  4. Edge cases: empty arena, malformed JSONL, restart counter sync
  5. Delete cleanup: messages.jsonl removed with arena
  6. Multi-message incremental flow
  7. File structure verification
"""

import json
import time
from pathlib import Path

import pytest

from cortex.arena import (
    Arena,
    ArenaEvent,
    ArenaManager,
    ArenaMessage,
    ArenaMode,
    ParticipantKind,
    WorkItemStatus,
)
from cortex.arena.manager import _atomic_write_json, _atomic_write_text


class TestJSONLDiskRoundTrip:
    """Messages and events survive full persist → reload cycle via ArenaManager."""

    def test_messages_survive_disk_round_trip(self, tmp_path):
        """Messages with metadata persist to messages.jsonl and reload correctly."""
        storage = str(tmp_path / "arenas")
        mgr1 = ArenaManager(storage_dir=storage)
        arena = mgr1.create_arena(title="Msg RT")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Hello", metadata={"stance": "propose"})
        arena.append_message(participant=agent, content="World", metadata={"stance": "agree"})
        mgr1.flush_pending()

        mgr2 = ArenaManager(storage_dir=storage)
        restored = mgr2.get_arena(arena.arena_id)
        assert restored is not None
        assert len(restored.messages) == 2
        assert restored.messages[0].content == "Hello"
        assert restored.messages[0].metadata.get("stance") == "propose"
        assert restored.messages[1].content == "World"
        assert restored.messages[1].metadata.get("stance") == "agree"

    def test_events_survive_disk_round_trip(self, tmp_path):
        """Events persist to events.jsonl and reload correctly."""
        storage = str(tmp_path / "arenas")
        mgr1 = ArenaManager(storage_dir=storage)
        arena = mgr1.create_arena(title="Evt RT")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Trigger events")
        mgr1.flush_pending()

        mgr2 = ArenaManager(storage_dir=storage)
        restored = mgr2.get_arena(arena.arena_id)
        assert restored is not None
        assert len(restored.events) > 0
        event_types = [e.event_type for e in restored.events]
        assert "arena.created" in event_types
        assert "message.created" in event_types

    def test_work_items_still_in_arena_json(self, tmp_path):
        """Work items remain in arena.json (not migrated to JSONL)."""
        storage = str(tmp_path / "arenas")
        mgr1 = ArenaManager(storage_dir=storage)
        arena = mgr1.create_arena(title="WI Test")
        arena.add_work_item(work_item_id="T1", title="Task 1")
        arena.add_work_item(work_item_id="T2", title="Task 2", depends_on=["T1"])
        mgr1.flush_pending()

        mgr2 = ArenaManager(storage_dir=storage)
        restored = mgr2.get_arena(arena.arena_id)
        assert restored is not None
        assert len(restored.work_items) == 2
        assert restored.work_items["T2"].depends_on == ["T1"]

    def test_participants_still_in_arena_json(self, tmp_path):
        """Participants remain in arena.json."""
        storage = str(tmp_path / "arenas")
        mgr1 = ArenaManager(storage_dir=storage)
        arena = mgr1.create_arena(title="Part Test")
        arena.add_participant(name="Alice", kind=ParticipantKind.AGENT)
        arena.add_participant(name="Bob", kind=ParticipantKind.USER)
        mgr1.flush_pending()

        mgr2 = ArenaManager(storage_dir=storage)
        restored = mgr2.get_arena(arena.arena_id)
        assert restored is not None
        assert len(restored.participants) == 2


class TestJSONLFileStructure:
    """Verify the physical file structure on disk."""

    def test_messages_jsonl_file_exists(self, tmp_path):
        """messages.jsonl is created on disk after persist."""
        storage = str(tmp_path / "arenas")
        mgr = ArenaManager(storage_dir=storage)
        arena = mgr.create_arena(title="File Check")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Test")
        mgr.flush_pending()

        arena_dir = tmp_path / "arenas" / arena.arena_id
        assert (arena_dir / "arena.json").exists()
        assert (arena_dir / "messages.jsonl").exists()
        assert (arena_dir / "events.jsonl").exists()
        assert (arena_dir / "transcript.md").exists()

    def test_arena_json_does_not_contain_messages(self, tmp_path):
        """arena.json no longer contains messages or events keys."""
        storage = str(tmp_path / "arenas")
        mgr = ArenaManager(storage_dir=storage)
        arena = mgr.create_arena(title="No Msg In JSON")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Should not be in arena.json")
        mgr.flush_pending()

        arena_file = tmp_path / "arenas" / arena.arena_id / "arena.json"
        data = json.loads(arena_file.read_text())
        assert "messages" not in data
        assert "events" not in data
        # But metadata is still there
        assert data["title"] == "No Msg In JSON"
        assert len(data["participants"]) == 1

    def test_messages_jsonl_contains_valid_json_lines(self, tmp_path):
        """Each line of messages.jsonl is valid JSON with expected fields."""
        storage = str(tmp_path / "arenas")
        mgr = ArenaManager(storage_dir=storage)
        arena = mgr.create_arena(title="JSONL Validate")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Line1")
        arena.append_message(participant=agent, content="Line2")
        mgr.flush_pending()

        msg_file = tmp_path / "arenas" / arena.arena_id / "messages.jsonl"
        lines = [l for l in msg_file.read_text().splitlines() if l.strip()]
        assert len(lines) == 2
        for line in lines:
            obj = json.loads(line)
            assert "content" in obj
            assert "participant_id" in obj
        assert json.loads(lines[0])["content"] == "Line1"
        assert json.loads(lines[1])["content"] == "Line2"

    def test_arena_json_is_small(self, tmp_path):
        """arena.json stays small regardless of message count."""
        storage = str(tmp_path / "arenas")
        mgr = ArenaManager(storage_dir=storage)
        arena = mgr.create_arena(title="Size Test")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        # Add many messages
        for i in range(50):
            arena.append_message(participant=agent, content=f"Message #{i}: {'x' * 100}")
        mgr.flush_pending()

        arena_file = tmp_path / "arenas" / arena.arena_id / "arena.json"
        msg_file = tmp_path / "arenas" / arena.arena_id / "messages.jsonl"
        # arena.json should be small (no messages)
        arena_size = arena_file.stat().st_size
        msg_size = msg_file.stat().st_size
        assert arena_size < 8000, f"arena.json too large: {arena_size} bytes"
        assert msg_size > arena_size, "messages.jsonl should be larger than arena.json"


class TestJSONLIncrementalAppend:
    """Verify incremental append mode works correctly."""

    def test_incremental_appends_new_messages(self, tmp_path):
        """After initial persist, new messages are appended (not rewritten)."""
        storage = str(tmp_path / "arenas")
        mgr = ArenaManager(storage_dir=storage)
        arena = mgr.create_arena(title="Incr Append")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)

        # First message → triggers full write
        arena.append_message(participant=agent, content="First")
        mgr.flush_pending()

        msg_file = tmp_path / "arenas" / arena.arena_id / "messages.jsonl"
        lines_after_first = len([l for l in msg_file.read_text().splitlines() if l.strip()])
        assert lines_after_first == 1

        # Second message → should append (incremental)
        arena.append_message(participant=agent, content="Second")
        mgr.flush_pending()

        lines_after_second = [l for l in msg_file.read_text().splitlines() if l.strip()]
        assert len(lines_after_second) == 2
        assert json.loads(lines_after_second[0])["content"] == "First"
        assert json.loads(lines_after_second[1])["content"] == "Second"

    def test_persisted_counts_track_correctly(self, tmp_path):
        """_persisted_message_count and _persisted_event_count advance after I/O."""
        storage = str(tmp_path / "arenas")
        mgr = ArenaManager(storage_dir=storage)
        arena = mgr.create_arena(title="Count Track")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)

        arena.append_message(participant=agent, content="Msg1")
        mgr.flush_pending()
        assert arena._persisted_message_count >= 1
        assert arena._persisted_event_count >= 1

        old_msg_count = arena._persisted_message_count
        old_evt_count = arena._persisted_event_count

        arena.append_message(participant=agent, content="Msg2")
        mgr.flush_pending()
        assert arena._persisted_message_count > old_msg_count
        assert arena._persisted_event_count > old_evt_count

    def test_reload_preserves_persisted_counts(self, tmp_path):
        """After reload, persisted counts are set correctly for incremental mode."""
        storage = str(tmp_path / "arenas")
        mgr1 = ArenaManager(storage_dir=storage)
        arena = mgr1.create_arena(title="Count Reload")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Msg1")
        arena.append_message(participant=agent, content="Msg2")
        mgr1.flush_pending()

        mgr2 = ArenaManager(storage_dir=storage)
        restored = mgr2.get_arena(arena.arena_id)
        assert restored is not None
        assert restored._persisted_message_count == 2
        assert restored._persisted_event_count > 0

    def test_multi_restart_incremental_append(self, tmp_path):
        """Messages accumulate correctly across multiple restart cycles."""
        storage = str(tmp_path / "arenas")
        arena_id = None

        # Cycle 1: create + 2 messages
        mgr1 = ArenaManager(storage_dir=storage)
        arena = mgr1.create_arena(title="Multi Restart")
        arena_id = arena.arena_id
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Cycle1-Msg1")
        arena.append_message(participant=agent, content="Cycle1-Msg2")
        mgr1.flush_pending()

        # Cycle 2: reload + 2 more messages
        mgr2 = ArenaManager(storage_dir=storage)
        arena2 = mgr2.get_arena(arena_id)
        assert len(arena2.messages) == 2
        agent2 = list(arena2.participants.values())[0]
        arena2.append_message(participant=agent2, content="Cycle2-Msg3")
        arena2.append_message(participant=agent2, content="Cycle2-Msg4")
        mgr2.flush_pending()

        # Cycle 3: reload and verify all 4 messages
        mgr3 = ArenaManager(storage_dir=storage)
        arena3 = mgr3.get_arena(arena_id)
        assert len(arena3.messages) == 4
        contents = [m.content for m in arena3.messages]
        assert contents == ["Cycle1-Msg1", "Cycle1-Msg2", "Cycle2-Msg3", "Cycle2-Msg4"]


class TestJSONLBackwardCompatibility:
    """Verify graceful handling of legacy arena.json with embedded messages/events."""

    def test_legacy_arena_json_with_messages(self, tmp_path):
        """Old arena.json containing messages is loaded if no messages.jsonl exists."""
        arena_dir = tmp_path / "arenas" / "legacy_arena"
        arena_dir.mkdir(parents=True)

        # Write a legacy arena.json that contains messages (old format)
        legacy_data = {
            "arena_id": "legacy_arena",
            "title": "Legacy",
            "goal": "",
            "status": "active",
            "mode": "discuss",
            "orchestration_policy": "handoff",
            "metadata": {},
            "participants": [],
            "messages": [
                {
                    "message_id": "m1",
                    "arena_id": "legacy_arena",
                    "participant_id": "p1",
                    "content": "Legacy message",
                    "metadata": {},
                    "timestamp": time.time(),
                }
            ],
            "events": [
                {
                    "event_id": "e1",
                    "arena_id": "legacy_arena",
                    "event_type": "arena.created",
                    "payload": {},
                    "timestamp": time.time(),
                }
            ],
            "work_items": [],
            "artifacts": [],
            "discussion_signals": [],
            "task_state": {},
            "shared_memory": {},
            "created_at": time.time(),
            "last_active": time.time(),
            "last_speaker_id": "",
            "last_agent_speaker_id": "",
            "pending_handoff_target": "",
            "pending_handoff_summary": "",
            "pending_handoff_source_id": "",
            "pending_mentions": [],
            "discussion_status": "active",
            "termination_reason": "",
            "moderator_participant_id": "",
            "pending_moderator_review": False,
        }
        _atomic_write_json(arena_dir / "arena.json", legacy_data)
        # No messages.jsonl or events.jsonl — old format

        mgr = ArenaManager(storage_dir=str(tmp_path / "arenas"))
        restored = mgr.get_arena("legacy_arena")
        assert restored is not None
        assert restored.title == "Legacy"
        # Messages from legacy arena.json
        assert len(restored.messages) == 1
        assert restored.messages[0].content == "Legacy message"
        # Events from legacy arena.json
        assert len(restored.events) == 1

    def test_jsonl_overrides_legacy_arena_json(self, tmp_path):
        """When messages.jsonl exists, it takes priority over arena.json messages."""
        arena_dir = tmp_path / "arenas" / "override_test"
        arena_dir.mkdir(parents=True)

        legacy_data = {
            "arena_id": "override_test",
            "title": "Override",
            "goal": "",
            "status": "active",
            "mode": "discuss",
            "orchestration_policy": "handoff",
            "metadata": {},
            "participants": [],
            "messages": [
                {
                    "message_id": "old_msg",
                    "arena_id": "override_test",
                    "participant_id": "p1",
                    "content": "Old from arena.json",
                    "metadata": {},
                    "timestamp": time.time(),
                }
            ],
            "events": [],
            "work_items": [],
            "artifacts": [],
            "discussion_signals": [],
            "task_state": {},
            "shared_memory": {},
            "created_at": time.time(),
            "last_active": time.time(),
            "last_speaker_id": "",
            "last_agent_speaker_id": "",
            "pending_handoff_target": "",
            "pending_handoff_summary": "",
            "pending_handoff_source_id": "",
            "pending_mentions": [],
            "discussion_status": "active",
            "termination_reason": "",
            "moderator_participant_id": "",
            "pending_moderator_review": False,
        }
        _atomic_write_json(arena_dir / "arena.json", legacy_data)

        # Write messages.jsonl with DIFFERENT content
        msg_line = json.dumps({
            "message_id": "new_msg",
            "arena_id": "override_test",
            "participant_id": "p1",
            "content": "New from JSONL",
            "metadata": {},
            "timestamp": time.time(),
        })
        (arena_dir / "messages.jsonl").write_text(msg_line + "\n")

        mgr = ArenaManager(storage_dir=str(tmp_path / "arenas"))
        restored = mgr.get_arena("override_test")
        assert restored is not None
        # JSONL takes priority
        assert len(restored.messages) == 1
        assert restored.messages[0].content == "New from JSONL"


class TestJSONLEdgeCases:
    """Edge cases and error resilience."""

    def test_empty_arena_persist_and_reload(self, tmp_path):
        """Arena with no messages or events persists and reloads cleanly."""
        storage = str(tmp_path / "arenas")
        mgr1 = ArenaManager(storage_dir=storage)
        arena = mgr1.create_arena(title="Empty")
        mgr1.flush_pending()

        mgr2 = ArenaManager(storage_dir=storage)
        restored = mgr2.get_arena(arena.arena_id)
        assert restored is not None
        assert restored.title == "Empty"
        # Will have some events (arena.created) but no user messages
        assert len(restored.messages) == 0

    def test_malformed_jsonl_lines_skipped(self, tmp_path):
        """Malformed lines in JSONL files are silently skipped."""
        arena_dir = tmp_path / "arenas" / "malformed_test"
        arena_dir.mkdir(parents=True)

        # Write valid arena.json
        arena_data = {
            "arena_id": "malformed_test",
            "title": "Malformed",
            "goal": "",
            "status": "active",
            "mode": "discuss",
            "orchestration_policy": "handoff",
            "metadata": {},
            "participants": [],
            "work_items": [],
            "artifacts": [],
            "discussion_signals": [],
            "task_state": {},
            "shared_memory": {},
            "created_at": time.time(),
            "last_active": time.time(),
            "last_speaker_id": "",
            "last_agent_speaker_id": "",
            "pending_handoff_target": "",
            "pending_handoff_summary": "",
            "pending_handoff_source_id": "",
            "pending_mentions": [],
            "discussion_status": "active",
            "termination_reason": "",
            "moderator_participant_id": "",
            "pending_moderator_review": False,
        }
        _atomic_write_json(arena_dir / "arena.json", arena_data)

        # Write messages.jsonl with some malformed lines
        good_msg = json.dumps({
            "message_id": "good",
            "arena_id": "malformed_test",
            "participant_id": "p1",
            "content": "Good message",
            "metadata": {},
            "timestamp": time.time(),
        })
        (arena_dir / "messages.jsonl").write_text(
            "THIS IS NOT JSON\n"
            + good_msg + "\n"
            + "{truncated\n"
            + "\n"  # empty line
        )

        mgr = ArenaManager(storage_dir=str(tmp_path / "arenas"))
        restored = mgr.get_arena("malformed_test")
        assert restored is not None
        # Only the one good line should be loaded
        assert len(restored.messages) == 1
        assert restored.messages[0].content == "Good message"

    def test_delete_arena_cleans_up_jsonl_files(self, tmp_path):
        """Deleting an arena removes messages.jsonl and events.jsonl too."""
        storage = str(tmp_path / "arenas")
        mgr = ArenaManager(storage_dir=storage)
        arena = mgr.create_arena(title="Delete Test")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Soon deleted")
        mgr.flush_pending()

        arena_dir = tmp_path / "arenas" / arena.arena_id
        assert arena_dir.exists()
        assert (arena_dir / "messages.jsonl").exists()

        mgr.delete_arena(arena.arena_id)
        # The entire directory should be gone
        assert not arena_dir.exists()

    def test_to_persisted_dict_excludes_messages_events(self):
        """Arena.to_persisted_dict() does not contain messages or events keys."""
        mgr = ArenaManager()
        arena = mgr.create_arena(title="Dict Check")
        agent = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Test")
        arena.append_event("test.event", {"key": "value"})

        data = arena.to_persisted_dict()
        assert "messages" not in data
        assert "events" not in data
        assert "participants" in data
        assert "work_items" in data
        assert "title" in data
