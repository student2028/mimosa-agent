"""
Integration & Stress tests for Cortex Arena.

These tests exercise the full lifecycle and cross-cutting concerns:
- Arena serialization round-trip (to_persisted_dict / from_persisted_dict)
- WorkItem serialization preserves DAG state
- Orchestrator prompt includes Digest instructions for moderator
- DAG stress test (20-node deep chain)
- Full lifecycle: create → participants → debate → DAG → orchestrator intervention → conclude
- ArenaManager lifecycle (create, list, retire)
"""
import pytest
import time
from cortex.arena import (
    Arena,
    ArenaManager,
    ArenaMode,
    ArenaOrchestrator,
    ArenaParticipant,
    ArtifactKind,
    DiscussionStatus,
    ParticipantKind,
    WorkItem,
    WorkItemStatus,
)


class TestArenaSerialization:
    """Test that serializing and deserializing an Arena preserves all state."""

    def test_work_items_survive_round_trip(self):
        """WorkItems with DAG dependencies survive serialization."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Serialization Test", mode=ArenaMode.DEVELOP)

        arena.add_work_item(work_item_id="A", title="Auth Module")
        arena.add_work_item(work_item_id="B", title="DB Schema", depends_on=["A"])
        arena.update_work_item("A", status=WorkItemStatus.COMPLETED)

        # Serialize and restore
        data = arena.to_persisted_dict()
        restored = Arena.from_persisted_dict(data)

        assert len(restored.work_items) == 2
        assert restored.work_items["A"].status == WorkItemStatus.COMPLETED
        assert restored.work_items["B"].status == WorkItemStatus.READY
        assert restored.work_items["B"].depends_on == ["A"]

    def test_messages_survive_round_trip(self):
        """Messages are stored in JSONL files, not in arena.json dict."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Message Serialize")

        agent = arena.add_participant(name="Agent1", kind=ParticipantKind.AGENT)
        arena.append_message(participant=agent, content="Hello world", metadata={"stance": "propose"})

        data = arena.to_persisted_dict()
        # Messages are no longer in the persisted dict (stored in messages.jsonl)
        assert "messages" not in data
        # But participants and other metadata survive
        restored = Arena.from_persisted_dict(data)
        assert len(restored.participants) == 1

    def test_moderator_flag_survives_round_trip(self):
        """pending_moderator_review flag survives serialization."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Flag Persistence")

        arena.pending_moderator_review = True
        data = arena.to_persisted_dict()
        restored = Arena.from_persisted_dict(data)

        assert restored.pending_moderator_review is True

    def test_artifacts_survive_round_trip(self):
        """Arena artifacts survive serialization."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Artifact Persist")

        arena.add_artifact(
            kind=ArtifactKind.EVIDENCE,
            title="Test Results",
            content="All 37 tests passed.",
            created_by="Agent1",
        )

        data = arena.to_persisted_dict()
        restored = Arena.from_persisted_dict(data)

        assert len(restored.artifacts) == 1
        artifact = list(restored.artifacts.values())[0]
        assert artifact.title == "Test Results"
        assert artifact.kind == ArtifactKind.EVIDENCE


class TestDAGStress:
    """Stress tests for the DAG Work Item system."""

    def test_deep_linear_chain(self):
        """20-node deep linear chain: completing root unlocks entire chain sequentially."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Deep Chain", mode=ArenaMode.DEVELOP)

        # Build chain: 0 → 1 → 2 → ... → 19
        arena.add_work_item(work_item_id="TASK-0", title="Task 0")
        for i in range(1, 20):
            arena.add_work_item(
                work_item_id=f"TASK-{i}", title=f"Task {i}",
                depends_on=[f"TASK-{i-1}"],
            )

        # Only TASK-0 should be READY
        ready = arena.get_ready_work_items()
        assert len(ready) == 1
        assert ready[0].work_item_id == "TASK-0"

        # Complete them one by one, each should unlock the next
        for i in range(20):
            item = arena.work_items[f"TASK-{i}"]
            assert item.status == WorkItemStatus.READY, f"TASK-{i} should be READY"
            arena.update_work_item(f"TASK-{i}", status=WorkItemStatus.COMPLETED)

        # All should be completed
        assert all(
            item.status == WorkItemStatus.COMPLETED
            for item in arena.work_items.values()
        )

    def test_wide_fan_in(self):
        """10 independent tasks → single sink that depends on all 10."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Wide Fan-In", mode=ArenaMode.DEVELOP)

        for i in range(10):
            arena.add_work_item(work_item_id=f"SRC-{i}", title=f"Source {i}")

        sink = arena.add_work_item(
            work_item_id="SINK", title="Final Merge",
            depends_on=[f"SRC-{i}" for i in range(10)],
        )
        assert sink.status == WorkItemStatus.PENDING

        # Complete 9 sources — sink still pending
        for i in range(9):
            arena.update_work_item(f"SRC-{i}", status=WorkItemStatus.COMPLETED)
        assert sink.status == WorkItemStatus.PENDING

        # Complete the last one — sink unlocks
        arena.update_work_item("SRC-9", status=WorkItemStatus.COMPLETED)
        assert sink.status == WorkItemStatus.READY

    def test_performance_100_nodes(self):
        """100-node DAG should resolve within a reasonable time (<1s)."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Perf 100", mode=ArenaMode.DEVELOP)

        # Build a layered DAG: 10 layers of 10 nodes each
        for layer in range(10):
            for node in range(10):
                nid = f"L{layer}-N{node}"
                deps = [f"L{layer-1}-N{node}"] if layer > 0 else []
                arena.add_work_item(work_item_id=nid, title=nid, depends_on=deps)

        start = time.time()
        # Complete layer 0 to cascade
        for node in range(10):
            arena.update_work_item(f"L0-N{node}", status=WorkItemStatus.COMPLETED)

        elapsed = time.time() - start
        assert elapsed < 1.0, f"DAG resolution took {elapsed:.2f}s (too slow)"

        # All layer-1 nodes should be READY now
        for node in range(10):
            assert arena.work_items[f"L1-N{node}"].status == WorkItemStatus.READY


class TestOrchestratorPrompt:
    """Test that the Orchestrator's system prompt contains required Digest instructions."""

    def test_moderator_prompt_contains_digest(self):
        """The moderator's system prompt must include Digest and micro-goal instructions."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Prompt Test")
        orch = ArenaOrchestrator()

        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        moderator = arena.add_participant(
            name="Orchestrator", kind=ParticipantKind.AGENT,
            metadata={"moderator": True},
        )

        prompt = orch.build_system_prompt(arena, moderator)
        assert "Digest" in prompt
        assert "micro-goal" in prompt
        assert "Hand off" in prompt
        assert "Orchestrator" in prompt

    def test_regular_agent_prompt_has_no_digest(self):
        """Non-moderator agents should NOT have Digest instructions."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Prompt Test 2")
        orch = ArenaOrchestrator()

        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        arena.add_participant(
            name="Orchestrator", kind=ParticipantKind.AGENT,
            metadata={"moderator": True},
        )

        prompt = orch.build_system_prompt(arena, agent)
        assert "Digest" not in prompt
        assert "stance: agree|disagree" in prompt


class TestFullLifecycle:
    """End-to-end lifecycle test simulating a real Super Think Tank session."""

    def test_debate_to_conclusion(self):
        """Full lifecycle: create → populate → debate → orchestrator intervention → conclude."""
        manager = ArenaManager()
        arena = manager.create_arena(title="FastAPI Auth Design", mode=ArenaMode.DEVELOP)
        orch = ArenaOrchestrator()

        # Add participants
        coder = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT,
                                      role_prompt="You write Python code.")
        reviewer = arena.add_participant(name="Reviewer", kind=ParticipantKind.AGENT,
                                         role_prompt="You review code for bugs.")
        moderator = arena.add_participant(name="Orchestrator", kind=ParticipantKind.AGENT,
                                           metadata={"moderator": True})

        # Create DAG tasks
        arena.add_work_item(work_item_id="AUTH", title="Write Auth Module")
        arena.add_work_item(work_item_id="DB", title="Write DB Schema")
        arena.add_work_item(work_item_id="TEST", title="Write Tests", depends_on=["AUTH", "DB"])

        assert arena.work_items["TEST"].status == WorkItemStatus.PENDING

        # Simulate 5 rounds of debate (no conclusion)
        for i in range(5):
            speaker = coder if i % 2 == 0 else reviewer
            arena.append_message(participant=speaker, content=f"Discussion point {i}")

        # Orchestrator should now be auto-invoked
        speakers = orch.choose_next_speakers(arena, turns=1)
        assert speakers[0].participant_id == moderator.participant_id

        # Moderator intervenes and forces consensus
        arena.append_message(
            participant=moderator,
            content="Digest: Coder wants JWT, Reviewer wants OAuth2. Micro-goal: Coder, implement JWT prototype.",
            metadata={"stance": "propose"},
        )

        # Complete tasks
        arena.update_work_item("AUTH", status=WorkItemStatus.COMPLETED)
        arena.update_work_item("DB", status=WorkItemStatus.COMPLETED)

        # TEST should auto-unlock
        assert arena.work_items["TEST"].status == WorkItemStatus.READY

        arena.update_work_item("TEST", status=WorkItemStatus.COMPLETED)

        # Add evidence
        arena.add_artifact(
            kind=ArtifactKind.EVIDENCE,
            title="Test Results",
            content="pytest: 37 passed, 0 failed",
            work_item_id="TEST",
            created_by=coder.participant_id,
        )

        assert len(arena.artifacts) == 1

        # Conclude
        arena.record_discussion_signal(
            moderator,
            stance="conclude",
            resolution="JWT-based auth adopted.",
            terminate="resolved",
        )

        # Verify full state
        assert len(arena.messages) == 6  # 5 debate + 1 moderator
        assert len(arena.work_items) == 3
        assert all(w.status == WorkItemStatus.COMPLETED for w in arena.work_items.values())


class TestArenaManagerLifecycle:
    """Test ArenaManager create/list/get operations."""

    def test_create_and_list(self):
        manager = ArenaManager()
        a1 = manager.create_arena(title="Arena 1")
        a2 = manager.create_arena(title="Arena 2")

        arenas = manager.list_arenas()
        ids = [a["arena_id"] for a in arenas]
        assert a1.arena_id in ids
        assert a2.arena_id in ids

    def test_get_nonexistent(self):
        manager = ArenaManager()
        assert manager.get_arena("FAKE_ID") is None

    def test_get_existing(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Findable")
        found = manager.get_arena(arena.arena_id)
        assert found is not None
        assert found.title == "Findable"


class TestEvidenceArtifacts:
    """Tests for Evidence-based debate artifacts (Direction 2 from to-do-list)."""

    def test_artifact_links_to_work_item(self):
        """Creating an artifact with work_item_id should add to the item's artifact_ids."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Artifact Link")
        arena.add_work_item(work_item_id="AUTH", title="Auth Module")

        artifact = arena.add_artifact(
            kind=ArtifactKind.EVIDENCE,
            title="Test Results",
            content="pytest: 37 passed",
            work_item_id="AUTH",
            created_by="coder-01",
        )

        assert artifact.artifact_id in arena.work_items["AUTH"].artifact_ids
        assert artifact.work_item_id == "AUTH"
        assert artifact.created_by == "coder-01"

    def test_invalid_artifact_kind_raises(self):
        """An invalid artifact kind string should raise ValueError."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Bad Kind")

        with pytest.raises(ValueError, match="invalid artifact kind"):
            arena.add_artifact(
                kind="mythical_kind",
                title="Bad Artifact",
                content="whatever",
            )

    def test_evidence_for_missing_work_item_still_creates(self):
        """Artifact pointing to a non-existent work_item should still be created."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Orphan Evidence")

        artifact = arena.add_artifact(
            kind=ArtifactKind.EVIDENCE,
            title="Orphan Results",
            content="pytest: 5 passed",
            work_item_id="NONEXISTENT",
        )

        assert artifact.artifact_id in arena.artifacts
        assert artifact.work_item_id == "NONEXISTENT"
        # No crash — the work_item_id is recorded but no linking occurs

    def test_multiple_artifacts_per_work_item(self):
        """Multiple artifacts can be linked to the same work item."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Multi Artifact")
        arena.add_work_item(work_item_id="DB", title="Database")

        a1 = arena.add_artifact(
            kind=ArtifactKind.EVIDENCE,
            title="Schema Review",
            content="Schema looks good",
            work_item_id="DB",
        )
        a2 = arena.add_artifact(
            kind=ArtifactKind.PATCH,
            title="Migration Script",
            content="ALTER TABLE ...",
            work_item_id="DB",
        )

        assert len(arena.work_items["DB"].artifact_ids) == 2
        assert a1.artifact_id in arena.work_items["DB"].artifact_ids
        assert a2.artifact_id in arena.work_items["DB"].artifact_ids

    def test_artifact_survives_serialization(self):
        """Artifacts with all fields survive round-trip serialization."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Artifact Serialize")
        arena.add_work_item(work_item_id="T1", title="Task 1")
        arena.add_artifact(
            kind=ArtifactKind.DECISION,
            title="Architecture Decision",
            content="Use microservices",
            work_item_id="T1",
            created_by="architect-01",
            metadata={"priority": "high"},
        )

        data = arena.to_persisted_dict()
        restored = Arena.from_persisted_dict(data)

        assert len(restored.artifacts) == 1
        artifact = list(restored.artifacts.values())[0]
        assert artifact.kind == ArtifactKind.DECISION
        assert artifact.title == "Architecture Decision"
        assert artifact.work_item_id == "T1"
        assert artifact.created_by == "architect-01"
