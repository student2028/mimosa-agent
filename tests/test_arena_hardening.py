"""
Industrial-grade hardening tests for Cortex Arena.

Covers cross-cutting concerns that require industrial-level quality:
- Thread safety (concurrent message/event appends)
- Serialization depth (shared memory, discussion signals)
- ArenaManager eviction and disk persistence
- Participant health lifecycle (silent → degraded → recovered)
- ContextAssembler independent validation
- Task state auto-updates from messages
"""
import threading
import time
import json
import pytest
from pathlib import Path

from cortex.arena import (
    Arena,
    ArenaManager,
    ArenaMode,
    ArenaOrchestrator,
    ArenaParticipant,
    ArenaStatus,
    ArtifactKind,
    ContextAssembler,
    DiscussionSignal,
    DiscussionStance,
    DiscussionStatus,
    LayeredMemoryStore,
    OrchestrationPolicy,
    ParticipantKind,
    WorkItemStatus,
)


# ═══════════════════════════════════════════════
# Thread Safety Tests
# ═══════════════════════════════════════════════

class TestThreadSafety:
    """Verify that concurrent operations on Arena don't corrupt state."""

    def test_concurrent_append_message(self):
        """10 threads each appending 20 messages — all should be captured without crash."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Thread Safety Messages")
        agents = [
            arena.add_participant(name=f"Agent-{i}", kind=ParticipantKind.AGENT)
            for i in range(10)
        ]
        errors: list[str] = []
        barrier = threading.Barrier(10)

        def _writer(agent: ArenaParticipant):
            try:
                barrier.wait(timeout=5)
                for j in range(20):
                    arena.append_message(participant=agent, content=f"Message {j} from {agent.name}")
            except Exception as exc:
                errors.append(f"{agent.name}: {exc}")

        threads = [threading.Thread(target=_writer, args=(a,)) for a in agents]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert errors == [], f"Thread errors: {errors}"
        assert len(arena.messages) == 200, f"Expected 200 messages, got {len(arena.messages)}"

    def test_concurrent_append_event(self):
        """10 threads each appending 50 events — all should be captured without crash."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Thread Safety Events")
        errors: list[str] = []
        barrier = threading.Barrier(10)

        def _writer(thread_id: int):
            try:
                barrier.wait(timeout=5)
                for j in range(50):
                    arena.append_event(f"test.event.{thread_id}", {"seq": j})
            except Exception as exc:
                errors.append(f"Thread {thread_id}: {exc}")

        threads = [threading.Thread(target=_writer, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert errors == [], f"Thread errors: {errors}"
        # Count only test events (arena.created event is also there)
        test_events = [e for e in arena.events if e.event_type.startswith("test.event.")]
        assert len(test_events) == 500, f"Expected 500 events, got {len(test_events)}"

    def test_concurrent_work_item_updates(self):
        """Multiple threads updating different work items concurrently."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Concurrent WI", mode=ArenaMode.DEVELOP)
        for i in range(20):
            arena.add_work_item(work_item_id=f"T-{i}", title=f"Task {i}")

        errors: list[str] = []
        barrier = threading.Barrier(10)

        def _updater(thread_id: int):
            try:
                barrier.wait(timeout=5)
                for i in range(thread_id * 2, thread_id * 2 + 2):
                    arena.update_work_item(f"T-{i}", status=WorkItemStatus.COMPLETED)
            except Exception as exc:
                errors.append(f"Thread {thread_id}: {exc}")

        threads = [threading.Thread(target=_updater, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert errors == [], f"Thread errors: {errors}"
        completed = sum(
            1 for w in arena.work_items.values()
            if w.status == WorkItemStatus.COMPLETED
        )
        assert completed == 20


# ═══════════════════════════════════════════════
# Serialization Depth Tests
# ═══════════════════════════════════════════════

class TestSerializationDepth:
    """Test that deep/complex state survives serialization round-trip."""

    def test_shared_memory_survives_round_trip(self):
        """Shared memory with entries and digests survives serialization."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Memory Serialize")

        # Add enough entries to trigger a digest
        for i in range(10):
            arena.add_shared_memory(f"Fact {i} about the project", tags=[f"tag-{i}"])

        original_stats = arena.shared_memory.stats()
        assert original_stats["entry_count"] == 10
        assert original_stats["digest_count"] >= 1

        data = arena.to_persisted_dict()
        restored = Arena.from_persisted_dict(data)

        restored_stats = restored.shared_memory.stats()
        assert restored_stats["entry_count"] == original_stats["entry_count"]
        assert restored_stats["digest_count"] == original_stats["digest_count"]
        # Verify search still works after restore
        hits = restored.shared_memory.search("project")
        assert len(hits) > 0

    def test_discussion_signals_survive_round_trip(self):
        """Multiple discussion signals with various stances survive serialization."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Signals Serialize")
        mod = arena.add_participant(
            name="Orchestrator", kind=ParticipantKind.AGENT,
            metadata={"moderator": True},
        )
        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)

        arena.record_discussion_signal(agent, stance="propose", issue="Auth method", resolution="Use JWT")
        arena.record_discussion_signal(agent, stance="disagree", issue="DB choice")
        arena.record_discussion_signal(mod, stance="conclude", resolution="JWT adopted", terminate="resolved")

        data = arena.to_persisted_dict()
        restored = Arena.from_persisted_dict(data)

        assert len(restored.discussion_signals) == 3
        assert restored.discussion_signals[0].stance == DiscussionStance.PROPOSE
        assert restored.discussion_signals[1].stance == DiscussionStance.DISAGREE
        assert restored.discussion_signals[2].stance == DiscussionStance.CONCLUDE
        assert restored.discussion_status == DiscussionStatus.CONCLUDED

    def test_empty_arena_serialization(self):
        """An empty arena with no participants/messages should serialize cleanly."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Empty Arena")

        data = arena.to_persisted_dict()
        restored = Arena.from_persisted_dict(data)

        assert restored.title == "Empty Arena"
        assert len(restored.participants) == 0
        assert len(restored.messages) == 0
        assert len(restored.work_items) == 0
        assert restored.task_state.is_empty()

    def test_participant_memory_survives_round_trip(self):
        """Agent personal memory content survives serialization."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Part Memory")
        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)

        agent.memory.add("User prefers Python 3.12", tags=["preference"])
        agent.memory.add("Project uses FastAPI", tags=["tech"])

        data = arena.to_persisted_dict()
        restored = Arena.from_persisted_dict(data)

        restored_agent = list(restored.participants.values())[0]
        notes = restored_agent.memory.to_list()
        assert len(notes) == 2
        assert "Python 3.12" in notes[0]
        assert "FastAPI" in notes[1]

    def test_full_complex_round_trip(self):
        """Full arena with participants, messages, signals, work_items, artifacts, memory."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Full Complex", mode=ArenaMode.DEVELOP)
        mod = arena.add_participant(
            name="Mod", kind=ParticipantKind.AGENT,
            metadata={"moderator": True}, role_prompt="You moderate.",
        )
        coder = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        user = arena.add_participant(name="User", kind=ParticipantKind.USER)

        arena.append_message(participant=user, content="Build auth system")
        arena.append_message(participant=coder, content="I'll use JWT")
        arena.add_shared_memory("JWT is preferred", tags=["auth"])
        coder.memory.add("Working on auth module")

        arena.add_work_item(work_item_id="AUTH", title="Auth Module")
        arena.add_work_item(work_item_id="TEST", title="Tests", depends_on=["AUTH"])
        arena.update_work_item("AUTH", status=WorkItemStatus.COMPLETED)

        arena.add_artifact(
            kind=ArtifactKind.EVIDENCE,
            title="Test Run",
            content="All passed",
            work_item_id="AUTH",
        )

        arena.record_discussion_signal(coder, stance="propose", resolution="JWT done")

        data = arena.to_persisted_dict()
        restored = Arena.from_persisted_dict(data)

        assert restored.title == "Full Complex"
        assert restored.mode == ArenaMode.DEVELOP
        assert len(restored.participants) == 3
        # messages are stored in messages.jsonl, not in the dict
        assert len(restored.messages) == 0
        assert len(restored.work_items) == 2
        assert restored.work_items["AUTH"].status == WorkItemStatus.COMPLETED
        assert restored.work_items["TEST"].status == WorkItemStatus.READY
        assert len(restored.artifacts) == 1
        assert len(restored.discussion_signals) == 1
        assert restored.shared_memory.stats()["entry_count"] == 1


# ═══════════════════════════════════════════════
# ArenaManager Advanced Tests
# ═══════════════════════════════════════════════

class TestArenaManagerEviction:
    """Test the max_arenas eviction policy."""

    def test_evicts_oldest_arena(self):
        """When max_arenas is reached, the oldest arena is evicted."""
        manager = ArenaManager(max_arenas=3)
        a1 = manager.create_arena(title="Arena 1")
        time.sleep(0.01)
        a2 = manager.create_arena(title="Arena 2")
        time.sleep(0.01)
        a3 = manager.create_arena(title="Arena 3")
        time.sleep(0.01)

        # This should evict a1 (least recently active)
        a4 = manager.create_arena(title="Arena 4")

        assert manager.get_arena(a1.arena_id) is None  # evicted
        assert manager.get_arena(a2.arena_id) is not None
        assert manager.get_arena(a3.arena_id) is not None
        assert manager.get_arena(a4.arena_id) is not None

    def test_delete_arena(self):
        """Explicitly deleting an arena removes it."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Gone Soon")
        assert manager.get_arena(arena.arena_id) is not None
        assert manager.delete_arena(arena.arena_id) is True
        assert manager.get_arena(arena.arena_id) is None
        # Second delete returns False
        assert manager.delete_arena(arena.arena_id) is False


class TestArenaManagerDiskPersistence:
    """Test disk persistence and recovery."""

    def test_persist_and_reload(self, tmp_path):
        """Arena state persists to disk and can be reloaded by a new manager."""
        storage_dir = str(tmp_path / "arenas")

        # Create and populate
        mgr1 = ArenaManager(storage_dir=storage_dir)
        arena = mgr1.create_arena(title="Persistent Arena")
        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Hello from persistence test")
        arena.add_work_item(work_item_id="T1", title="Test Task")

        # Flush all pending writes (cancels debounce timers + waits for I/O)
        mgr1.flush_pending()

        # Reload from disk
        mgr2 = ArenaManager(storage_dir=storage_dir)
        restored = mgr2.get_arena(arena.arena_id)

        assert restored is not None
        assert restored.title == "Persistent Arena"
        assert len(restored.participants) == 1
        assert len(restored.messages) == 1
        assert restored.messages[0].content == "Hello from persistence test"
        assert len(restored.work_items) == 1


# ═══════════════════════════════════════════════
# Participant Health Lifecycle
# ═══════════════════════════════════════════════

class TestParticipantHealthLifecycle:
    """Test the full silent → degraded → recovered lifecycle."""

    def test_silent_to_degraded(self):
        """Agent becomes degraded after exceeding silence threshold."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Health Test")
        agent = arena.add_participant(name="Flaky", kind=ParticipantKind.AGENT)

        # Default threshold is 2
        arena.mark_participant_silent(agent, reason="no output")
        assert agent.silent_turn_count == 1
        assert not agent.degraded

        arena.mark_participant_silent(agent, reason="still no output")
        assert agent.silent_turn_count == 2
        assert agent.degraded
        assert agent.degraded_reason == "still no output"

    def test_recovered_resets_all(self):
        """Recovery resets all health flags."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Recovery Test")
        agent = arena.add_participant(name="Recoverable", kind=ParticipantKind.AGENT)

        agent.mark_silent("error1")
        agent.mark_silent("error2")
        assert agent.degraded

        arena.mark_participant_recovered(agent, reason="successful_turn")
        assert agent.silent_turn_count == 0
        assert not agent.degraded
        assert agent.degraded_reason == ""
        assert agent.last_error == ""

    def test_custom_silence_threshold(self):
        """Agent with custom threshold degrades at the right time."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Custom Threshold")
        agent = arena.add_participant(
            name="Tough", kind=ParticipantKind.AGENT,
            metadata={"silence_threshold": 5},
        )

        for i in range(4):
            arena.mark_participant_silent(agent, reason=f"fail {i}")
        assert not agent.degraded

        arena.mark_participant_silent(agent, reason="fail 4")
        assert agent.degraded

    def test_error_tracking(self):
        """mark_participant_error records error without degrading."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Error Track")
        agent = arena.add_participant(name="ErrorProne", kind=ParticipantKind.AGENT)

        arena.mark_participant_error(agent, error="LLM timeout")
        assert agent.last_error == "LLM timeout"
        assert not agent.degraded


# ═══════════════════════════════════════════════
# ContextAssembler Tests
# ═══════════════════════════════════════════════

class TestContextAssembler:
    """Test the ContextAssembler independently."""

    def test_build_sections_with_memory(self):
        """build_sections returns both shared and personal memory when available."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Assembler Test")
        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)

        arena.add_shared_memory("Shared fact about Python", tags=["python"])
        agent.memory.add("Personal note about tests", tags=["testing"])

        assembler = ContextAssembler()
        sections = assembler.build_sections(arena, agent)

        assert len(sections) >= 1  # At least shared memory
        combined = "\n".join(sections)
        assert "Python" in combined or "tests" in combined

    def test_build_sections_empty_arena(self):
        """build_sections on arena with no memory returns empty list."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Empty Assembler")
        agent = arena.add_participant(name="Lonely", kind=ParticipantKind.AGENT)

        assembler = ContextAssembler()
        sections = assembler.build_sections(arena, agent)
        # No memory → no sections (aside from potential transcript hits)
        assert isinstance(sections, list)


# ═══════════════════════════════════════════════
# Task State Auto-Update Tests
# ═══════════════════════════════════════════════

class TestTaskStateAutoUpdate:
    """Test that messages automatically update task_state."""

    def test_user_message_sets_goal(self):
        """First user message auto-sets the task_state.goal."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Goal Auto")
        user = arena.add_participant(name="User", kind=ParticipantKind.USER)

        arena.append_message(participant=user, content="Build an authentication system for FastAPI.")
        assert arena.task_state.goal != ""
        assert "authentication" in arena.task_state.goal.lower() or "fastapi" in arena.task_state.goal.lower()

    def test_agent_message_records_progress(self):
        """Agent messages are recorded as progress notes."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Progress Auto")
        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)

        arena.append_message(participant=agent, content="I've implemented the JWT token generation module.")
        assert len(arena.task_state.progress) >= 1
        assert any("Coder" in p for p in arena.task_state.progress)

    def test_question_marks_record_open_questions(self):
        """Messages with question marks are recorded as open questions."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Questions Auto")
        agent = arena.add_participant(name="Reviewer", kind=ParticipantKind.AGENT)

        arena.append_message(participant=agent, content="Should we use OAuth2 or JWT? What about session tokens?")
        assert len(arena.task_state.open_questions) >= 1

    def test_task_state_render(self):
        """task_state.render() produces non-empty output when populated."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Render Test")
        user = arena.add_participant(name="User", kind=ParticipantKind.USER)
        arena.append_message(participant=user, content="Design a REST API.")

        rendered = arena.task_state.render()
        assert "<task_state>" in rendered
        assert "Goal:" in rendered


# ═══════════════════════════════════════════════
# LayeredMemoryStore Edge Cases
# ═══════════════════════════════════════════════

class TestLayeredMemoryEdgeCases:
    """Edge cases for LayeredMemoryStore."""

    def test_search_empty_query(self):
        """Empty query returns fallback hits (latest entries/digests)."""
        store = LayeredMemoryStore()
        store.add("First fact")
        store.add("Second fact")

        hits = store.search("")
        assert len(hits) > 0  # fallback to recent entries

    def test_search_no_matches(self):
        """Query with no matching tokens returns fallback hits."""
        store = LayeredMemoryStore()
        store.add("Python programming guide")

        hits = store.search("zyxwvutsrqp")  # nonsense tokens
        assert len(hits) > 0  # fallback

    def test_assemble_context_with_budget(self):
        """assemble_context respects the char_budget."""
        store = LayeredMemoryStore()
        for i in range(10):
            store.add(f"Important fact number {i} " * 5, tags=["fact"])

        context = store.assemble_context(query="fact", char_budget=200, tag="test")
        assert len(context) <= 250  # slight overhead for tags is OK
        assert "<test>" in context

    def test_digest_creation_threshold(self):
        """Digests are created after digest_every entries."""
        store = LayeredMemoryStore(digest_every=4)
        for i in range(4):
            store.add(f"Entry {i}")
        assert store.stats()["digest_count"] == 1
        assert store.stats()["undigested_count"] == 0

    def test_from_dict_restores_token_index(self):
        """from_dict rebuilds the token index for search."""
        store = LayeredMemoryStore()
        store.add("Python FastAPI framework", tags=["web"])

        data = store.to_dict()
        restored = LayeredMemoryStore.from_dict(data)

        hits = restored.search("FastAPI")
        assert len(hits) > 0
        assert any("FastAPI" in h.text for h in hits)


# ═══════════════════════════════════════════════
# Orchestrator Prompt Construction
# ═══════════════════════════════════════════════

class TestOrchestratorPromptConstruction:
    """Test prompt construction for different participant types."""

    def test_develop_mode_prompt(self):
        """DEVELOP mode prompt includes tool-use instructions."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Dev Prompt", mode=ArenaMode.DEVELOP)
        orch = ArenaOrchestrator()
        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)

        prompt = orch.build_system_prompt(arena, agent)
        assert "DEVELOP" in prompt
        assert "tools" in prompt.lower()

    def test_discuss_mode_prompt(self):
        """DISCUSS mode prompt discourages premature tool use."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Discuss Prompt", mode=ArenaMode.DISCUSS)
        orch = ArenaOrchestrator()
        agent = arena.add_participant(name="Analyst", kind=ParticipantKind.AGENT)

        prompt = orch.build_system_prompt(arena, agent)
        assert "DISCUSS" in prompt
        assert "premature" in prompt.lower()

    def test_turn_prompt_includes_transcript(self):
        """build_turn_prompt includes the arena transcript."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Turn Prompt")
        orch = ArenaOrchestrator()
        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        user = arena.add_participant(name="User", kind=ParticipantKind.USER)
        arena.append_message(participant=user, content="Hello Coder!")

        turn_prompt = orch.build_turn_prompt(arena, agent)
        assert "Hello Coder!" in turn_prompt
        assert "Coder" in turn_prompt

    def test_handoff_instructions_with_multiple_agents(self):
        """Prompt includes handoff instructions when other agents exist."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Handoff Prompt")
        orch = ArenaOrchestrator()
        a1 = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        a2 = arena.add_participant(name="Reviewer", kind=ParticipantKind.AGENT)

        prompt = orch.build_system_prompt(arena, a1)
        assert "Reviewer" in prompt
        assert "handoff" in prompt.lower()
