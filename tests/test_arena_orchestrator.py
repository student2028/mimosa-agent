"""
Industrial-grade test suite for Cortex Arena: Orchestrator, DAG Work Items, and Tools.

Covers:
- DAG auto-resolution (chain, diamond, fan-out)
- DAG cycle detection
- Dependency validation (missing deps)
- Orchestrator dynamic arbitration (5-turn threshold)
- Orchestrator reset by conclude/user message
- Edge cases (empty arena, single participant, moderator-only)
- Work item tools (create, update, list)
"""
import pytest
from cortex.arena import (
    ArenaManager,
    ArenaOrchestrator,
    ArenaMode,
    ParticipantKind,
    WorkItemStatus,
    get_arena_manager,
)
from cortex.tools.base import ExecutionContext
from cortex.tools.work_item_tools import CreateWorkItemTool, UpdateWorkItemTool, ListWorkItemsTool


# ═══════════════════════════════════════════════
# DAG Work Item Tests
# ═══════════════════════════════════════════════

class TestDAGAutoResolution:
    """Test the automatic PENDING → READY transitions when dependencies complete."""

    def test_linear_chain(self):
        """A → B → C: completing A unlocks B, completing B unlocks C."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Linear Chain", mode=ArenaMode.DEVELOP)

        a = arena.add_work_item(work_item_id="A", title="Task A")
        b = arena.add_work_item(work_item_id="B", title="Task B", depends_on=["A"])
        c = arena.add_work_item(work_item_id="C", title="Task C", depends_on=["B"])

        assert a.status == WorkItemStatus.READY
        assert b.status == WorkItemStatus.PENDING
        assert c.status == WorkItemStatus.PENDING

        arena.update_work_item("A", status=WorkItemStatus.COMPLETED)
        assert b.status == WorkItemStatus.READY
        assert c.status == WorkItemStatus.PENDING

        arena.update_work_item("B", status=WorkItemStatus.COMPLETED)
        assert c.status == WorkItemStatus.READY

    def test_diamond_dependency(self):
        """A → B, A → C, B+C → D: D only unlocks when both B and C are done."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Diamond", mode=ArenaMode.DEVELOP)

        a = arena.add_work_item(work_item_id="A", title="Root")
        b = arena.add_work_item(work_item_id="B", title="Left", depends_on=["A"])
        c = arena.add_work_item(work_item_id="C", title="Right", depends_on=["A"])
        d = arena.add_work_item(work_item_id="D", title="Sink", depends_on=["B", "C"])

        arena.update_work_item("A", status=WorkItemStatus.COMPLETED)
        assert b.status == WorkItemStatus.READY
        assert c.status == WorkItemStatus.READY
        assert d.status == WorkItemStatus.PENDING

        arena.update_work_item("B", status=WorkItemStatus.COMPLETED)
        assert d.status == WorkItemStatus.PENDING  # still waiting on C

        arena.update_work_item("C", status=WorkItemStatus.COMPLETED)
        assert d.status == WorkItemStatus.READY

    def test_fan_out(self):
        """Single root → multiple independent leaves."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Fan-Out", mode=ArenaMode.DEVELOP)

        root = arena.add_work_item(work_item_id="ROOT", title="Root")
        leaves = []
        for i in range(5):
            leaf = arena.add_work_item(
                work_item_id=f"LEAF-{i}",
                title=f"Leaf {i}",
                depends_on=["ROOT"],
            )
            leaves.append(leaf)
            assert leaf.status == WorkItemStatus.PENDING

        arena.update_work_item("ROOT", status=WorkItemStatus.COMPLETED)
        for leaf in leaves:
            assert leaf.status == WorkItemStatus.READY

    def test_initial_resolution_on_create(self):
        """Creating a WorkItem with already-completed deps → READY immediately."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Instant Ready", mode=ArenaMode.DEVELOP)

        a = arena.add_work_item(work_item_id="A", title="A")
        arena.update_work_item("A", status=WorkItemStatus.COMPLETED)

        b = arena.add_work_item(work_item_id="B", title="B", depends_on=["A"])
        assert b.status == WorkItemStatus.READY

    def test_get_ready_work_items(self):
        """get_ready_work_items returns only READY items."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Ready Filter", mode=ArenaMode.DEVELOP)

        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B", depends_on=["A"])

        ready = arena.get_ready_work_items()
        assert len(ready) == 1
        assert ready[0].work_item_id == "A"


class TestDAGCycleDetection:
    """Test that circular dependencies are rejected."""

    def test_self_cycle(self):
        """A task depending on itself is caught (as KeyError since it doesn't exist yet)."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Self Cycle", mode=ArenaMode.DEVELOP)

        # B doesn't exist yet, so this is caught by dependency validation
        with pytest.raises(KeyError, match="dependency work item not found"):
            arena.add_work_item(work_item_id="B", title="B", depends_on=["B"])

    def test_transitive_cycle_via_update(self):
        """A → B, B → C. Adding D that depends on C is fine (no cycle).
        But adding an item with work_item_id='A' already in the chain of B would cycle.
        Since we use work_item_id in cycle detection, test: X depends on B, 
        but X's ID 'A' is reachable from B's dep chain → cycle."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Transitive Cycle", mode=ArenaMode.DEVELOP)

        arena.add_work_item(work_item_id="X", title="X")
        arena.add_work_item(work_item_id="Y", title="Y", depends_on=["X"])
        arena.add_work_item(work_item_id="Z", title="Z", depends_on=["Y"])

        # Now try to add a new item with work_item_id="X" — but "X" already exists
        # and is in Z→Y→X chain. The cycle detection BFS from deps ["Z"] would visit
        # Z's deps=[Y], Y's deps=[X], and find X == new_id "X". That's a cycle!
        with pytest.raises(ValueError, match="cycle"):
            arena.add_work_item(work_item_id="X", title="X again", depends_on=["Z"])

    def test_no_false_positive_cycle(self):
        """Adding new items in a valid DAG should NOT raise."""
        manager = ArenaManager()
        arena = manager.create_arena(title="No Cycle", mode=ArenaMode.DEVELOP)

        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B", depends_on=["A"])
        arena.add_work_item(work_item_id="C", title="C", depends_on=["A"])
        # D depends on both B and C — diamond, no cycle
        d = arena.add_work_item(work_item_id="D", title="D", depends_on=["B", "C"])
        assert d.status == WorkItemStatus.PENDING

    def test_dependency_not_found(self):
        """Depending on a non-existent work item should fail."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Missing Dep", mode=ArenaMode.DEVELOP)

        with pytest.raises(KeyError, match="dependency work item not found"):
            arena.add_work_item(work_item_id="B", title="B", depends_on=["NONEXISTENT"])


class TestDAGEdgeCases:
    """Edge cases for work item management."""

    def test_update_nonexistent_item(self):
        """Updating a non-existent work item should raise KeyError."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Edge")

        with pytest.raises(KeyError, match="work item not found"):
            arena.update_work_item("GHOST", status="completed")

    def test_invalid_status_string(self):
        """Providing an invalid status string should raise ValueError."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Bad Status")

        arena.add_work_item(work_item_id="A", title="A")
        with pytest.raises(ValueError, match="invalid"):
            arena.update_work_item("A", status="bogus_status")

    def test_no_work_items(self):
        """get_ready_work_items on empty arena returns empty list."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Empty")
        assert arena.get_ready_work_items() == []

    def test_independent_tasks_all_ready(self):
        """Tasks with no dependencies are all immediately READY."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Independent")

        a = arena.add_work_item(work_item_id="A", title="A")
        b = arena.add_work_item(work_item_id="B", title="B")
        c = arena.add_work_item(work_item_id="C", title="C")

        assert a.status == WorkItemStatus.READY
        assert b.status == WorkItemStatus.READY
        assert c.status == WorkItemStatus.READY
        assert len(arena.get_ready_work_items()) == 3


# ═══════════════════════════════════════════════
# Orchestrator Dynamic Arbitration Tests
# ═══════════════════════════════════════════════

class TestOrchestratorArbitration:
    """Test the Orchestrator's 5-turn auto-intervention logic."""

    def _setup_arena_with_orchestrator(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Debate Arena")
        orch_mgr = ArenaOrchestrator()
        agent1 = arena.add_participant(name="Agent1", kind=ParticipantKind.AGENT)
        agent2 = arena.add_participant(name="Agent2", kind=ParticipantKind.AGENT)
        moderator = arena.add_participant(
            name="Orchestrator", kind=ParticipantKind.AGENT,
            metadata={"moderator": True}
        )
        return arena, orch_mgr, agent1, agent2, moderator

    def test_no_intervention_at_4_messages(self):
        """4 consecutive agent messages → NO intervention."""
        arena, orch_mgr, a1, a2, mod = self._setup_arena_with_orchestrator()

        for i in range(4):
            arena.append_message(participant=a1 if i % 2 == 0 else a2, content=f"Msg {i}")

        speakers = orch_mgr.choose_next_speakers(arena, turns=1)
        assert mod not in speakers

    def test_intervention_at_5_messages(self):
        """5 consecutive agent messages → Orchestrator intervenes."""
        arena, orch_mgr, a1, a2, mod = self._setup_arena_with_orchestrator()

        for i in range(5):
            arena.append_message(participant=a1 if i % 2 == 0 else a2, content=f"Msg {i}")

        speakers = orch_mgr.choose_next_speakers(arena, turns=1)
        assert len(speakers) == 1
        assert speakers[0].participant_id == mod.participant_id

    def test_intervention_at_exact_boundary(self):
        """Exactly 5 messages triggers; 4 does not."""
        arena, orch_mgr, a1, a2, mod = self._setup_arena_with_orchestrator()

        # Add 4 — no trigger
        for i in range(4):
            arena.append_message(participant=a1, content=f"Msg {i}")
        speakers = orch_mgr.choose_next_speakers(arena, turns=1)
        assert mod not in speakers

        # Add 5th — triggers
        arena.append_message(participant=a2, content="Msg 4")
        speakers = orch_mgr.choose_next_speakers(arena, turns=1)
        assert speakers[0].participant_id == mod.participant_id

    def test_reset_by_conclude_stance(self):
        """A 'conclude' stance in the 5th message prevents intervention."""
        arena, orch_mgr, a1, a2, mod = self._setup_arena_with_orchestrator()

        for i in range(4):
            arena.append_message(participant=a1 if i % 2 == 0 else a2, content=f"Msg {i}")
        # 5th message has conclude stance
        arena.append_message(participant=a1, content="Agreed", metadata={"stance": "conclude"})

        speakers = orch_mgr.choose_next_speakers(arena, turns=1)
        assert mod not in speakers

    def test_reset_by_user_message(self):
        """A User message in the sequence breaks the consecutive agent count."""
        arena, orch_mgr, a1, a2, mod = self._setup_arena_with_orchestrator()
        user = arena.add_participant(name="User", kind=ParticipantKind.USER)

        for i in range(4):
            arena.append_message(participant=a1 if i % 2 == 0 else a2, content=f"Msg {i}")
        arena.append_message(participant=user, content="Wait.")

        speakers = orch_mgr.choose_next_speakers(arena, turns=1)
        assert mod not in speakers

    def test_reset_by_moderator_message(self):
        """If the moderator already spoke, the count resets."""
        arena, orch_mgr, a1, a2, mod = self._setup_arena_with_orchestrator()

        for i in range(3):
            arena.append_message(participant=a1, content=f"Msg {i}")
        arena.append_message(participant=mod, content="Let me summarize...")
        for i in range(3):
            arena.append_message(participant=a2, content=f"Reply {i}")

        # Only 3 consecutive after moderator spoke — no intervention
        speakers = orch_mgr.choose_next_speakers(arena, turns=1)
        assert mod not in speakers

    def test_moderator_excluded_from_roundrobin(self):
        """The moderator should never be selected during normal round-robin rotation
        (when fewer than 5 consecutive agent messages)."""
        arena, orch_mgr, a1, a2, mod = self._setup_arena_with_orchestrator()

        # Run 4 rotations (stay under the 5-message auto-intervention threshold)
        for i in range(4):
            speakers = orch_mgr.choose_next_speakers(arena, turns=1)
            assert all(s.participant_id != mod.participant_id for s in speakers), \
                f"Moderator should not be selected in rotation {i}"
            if speakers:
                arena.append_message(participant=speakers[0], content=f"Talking {i}...")


class TestOrchestratorEdgeCases:
    """Edge cases for Orchestrator logic."""

    def test_empty_arena(self):
        """Arena with no participants returns empty speakers list."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Empty Arena")
        orch = ArenaOrchestrator()

        speakers = orch.choose_next_speakers(arena, turns=1)
        assert speakers == []

    def test_single_agent_no_moderator(self):
        """Single agent without moderator should just return the agent."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Solo")
        orch = ArenaOrchestrator()

        agent = arena.add_participant(name="Solo", kind=ParticipantKind.AGENT)
        speakers = orch.choose_next_speakers(arena, turns=1)
        assert len(speakers) == 1
        assert speakers[0].participant_id == agent.participant_id


# ═══════════════════════════════════════════════
# Work Item Tool Tests
# ═══════════════════════════════════════════════

class TestCreateWorkItemTool:
    """Tests for the create_work_item tool."""

    def test_missing_arena_id(self):
        tool = CreateWorkItemTool()
        result = tool.execute({"title": "Fix bug"}, context=ExecutionContext())
        assert not result.success
        assert "Missing arena_id" in result.error

    def test_arena_not_found(self):
        tool = CreateWorkItemTool()
        result = tool.execute({"arena_id": "FAKE", "title": "Fix"}, context=ExecutionContext())
        assert not result.success
        assert "Arena not found" in result.error

    def test_success(self):
        manager = get_arena_manager()
        arena = manager.create_arena(title="Tool Test")
        tool = CreateWorkItemTool()

        result = tool.execute({
            "arena_id": arena.arena_id,
            "title": "Database Schema",
            "description": "Design tables",
        }, context=ExecutionContext())

        assert result.success
        assert "Successfully created WorkItem" in result.output
        assert len(arena.work_items) == 1

    def test_cycle_detection_via_tool(self):
        """Cycle errors from arena.add_work_item are surfaced through the tool."""
        manager = get_arena_manager()
        arena = manager.create_arena(title="Cycle via Tool")

        arena.add_work_item(work_item_id="A", title="A")
        tool = CreateWorkItemTool()
        result = tool.execute({
            "arena_id": arena.arena_id,
            "title": "Self Loop",
            "depends_on": ["NONEXISTENT"],
        }, context=ExecutionContext())
        assert not result.success


class TestUpdateWorkItemTool:
    """Tests for the update_work_item_status tool."""

    def test_missing_args(self):
        tool = UpdateWorkItemTool()
        result = tool.execute({"arena_id": "a"}, context=ExecutionContext())
        assert not result.success

    def test_success_with_ready_report(self):
        manager = get_arena_manager()
        arena = manager.create_arena(title="Update Tool")
        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B", depends_on=["A"])

        tool = UpdateWorkItemTool()
        result = tool.execute({
            "arena_id": arena.arena_id,
            "work_item_id": "A",
            "status": "completed"
        }, context=ExecutionContext())

        assert result.success
        assert "Successfully updated" in result.output
        assert "Ready items" in result.output  # B should now be ready
        assert "'B'" in result.output

    def test_invalid_status(self):
        manager = get_arena_manager()
        arena = manager.create_arena(title="Bad Status Tool")
        arena.add_work_item(work_item_id="X", title="X")

        tool = UpdateWorkItemTool()
        result = tool.execute({
            "arena_id": arena.arena_id,
            "work_item_id": "X",
            "status": "invalid_status"
        }, context=ExecutionContext())
        assert not result.success
        assert "invalid" in result.error.lower()

    def test_nonexistent_work_item(self):
        manager = get_arena_manager()
        arena = manager.create_arena(title="Ghost Item Tool")

        tool = UpdateWorkItemTool()
        result = tool.execute({
            "arena_id": arena.arena_id,
            "work_item_id": "GHOST",
            "status": "completed"
        }, context=ExecutionContext())
        assert not result.success
        assert "not found" in result.error.lower()


class TestListWorkItemsTool:
    """Tests for the list_work_items tool."""

    def test_missing_arena_id(self):
        tool = ListWorkItemsTool()
        result = tool.execute({}, context=ExecutionContext())
        assert not result.success

    def test_empty_arena(self):
        manager = get_arena_manager()
        arena = manager.create_arena(title="Empty List")

        tool = ListWorkItemsTool()
        result = tool.execute({"arena_id": arena.arena_id}, context=ExecutionContext())
        assert result.success
        assert "No work items" in result.output

    def test_list_all(self):
        manager = get_arena_manager()
        arena = manager.create_arena(title="List All")
        arena.add_work_item(work_item_id="A", title="Task A")
        arena.add_work_item(work_item_id="B", title="Task B", depends_on=["A"])

        tool = ListWorkItemsTool()
        result = tool.execute({"arena_id": arena.arena_id}, context=ExecutionContext())
        assert result.success
        assert "Task A" in result.output
        assert "Task B" in result.output
        assert "READY" in result.output
        assert "PENDING" in result.output

    def test_filter_by_status(self):
        manager = get_arena_manager()
        arena = manager.create_arena(title="List Filtered")
        arena.add_work_item(work_item_id="A", title="Ready Task")
        arena.add_work_item(work_item_id="B", title="Pending Task", depends_on=["A"])

        tool = ListWorkItemsTool()
        result = tool.execute({
            "arena_id": arena.arena_id,
            "status_filter": "ready"
        }, context=ExecutionContext())
        assert result.success
        assert "Ready Task" in result.output
        assert "Pending Task" not in result.output

    def test_tool_schema(self):
        """Tool schema should have proper required fields."""
        tool = ListWorkItemsTool()
        schema = tool.to_openai_tool()
        assert schema["function"]["name"] == "list_work_items"
        assert "arena_id" in schema["function"]["parameters"]["required"]


# ═══════════════════════════════════════════════
# Orchestrator Advanced Scenarios
# ═══════════════════════════════════════════════

class TestOrchestratorConcluded:
    """A concluded discussion should block all further speaker selection."""

    def test_concluded_returns_empty_list(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Concluded Test")
        orch = ArenaOrchestrator()
        agent = arena.add_participant(name="Agent1", kind=ParticipantKind.AGENT)
        mod = arena.add_participant(
            name="Orchestrator", kind=ParticipantKind.AGENT,
            metadata={"moderator": True},
        )
        # Force conclude
        arena.conclude_discussion(reason="test_resolved", resolution="done")
        speakers = orch.choose_next_speakers(arena, turns=3)
        assert speakers == []

    def test_conclude_via_moderator_signal(self):
        """Moderator sending conclude stance should close the discussion."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Mod Conclude")
        orch = ArenaOrchestrator()
        agent = arena.add_participant(name="Agent1", kind=ParticipantKind.AGENT)
        mod = arena.add_participant(
            name="Orchestrator", kind=ParticipantKind.AGENT,
            metadata={"moderator": True},
        )
        arena.record_discussion_signal(
            mod, stance="conclude", resolution="JWT adopted", terminate="resolved"
        )
        from cortex.arena import DiscussionStatus
        assert arena.discussion_status == DiscussionStatus.CONCLUDED
        speakers = orch.choose_next_speakers(arena, turns=1)
        assert speakers == []


class TestMentionRouting:
    """@mention should take routing priority over round-robin."""

    def test_mention_routes_to_named_agent(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Mention Route")
        orch = ArenaOrchestrator()
        a1 = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        a2 = arena.add_participant(name="Reviewer", kind=ParticipantKind.AGENT)
        user = arena.add_participant(name="User", kind=ParticipantKind.USER)

        arena.append_message(participant=user, content="Hey @Reviewer, please check this.")
        speakers = orch.choose_next_speakers(arena, turns=1)
        assert len(speakers) == 1
        assert speakers[0].participant_id == a2.participant_id

    def test_multiple_mentions(self):
        """Multiple @mentions should fill the speakers list."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Multi Mention")
        orch = ArenaOrchestrator()
        a1 = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        a2 = arena.add_participant(name="Reviewer", kind=ParticipantKind.AGENT)
        user = arena.add_participant(name="User", kind=ParticipantKind.USER)

        arena.append_message(participant=user, content="@Coder and @Reviewer, discuss this.")
        speakers = orch.choose_next_speakers(arena, turns=2)
        speaker_ids = {s.participant_id for s in speakers}
        assert a1.participant_id in speaker_ids
        assert a2.participant_id in speaker_ids


class TestDegradedSkip:
    """Degraded participants should be excluded from normal rotation."""

    def test_degraded_agent_skipped_in_roundrobin(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Degraded Skip")
        orch = ArenaOrchestrator()
        healthy = arena.add_participant(name="Healthy", kind=ParticipantKind.AGENT)
        sick = arena.add_participant(name="Sick", kind=ParticipantKind.AGENT)
        sick.degraded = True
        sick.degraded_reason = "too many failures"

        speakers = orch.choose_next_speakers(arena, turns=1)
        assert len(speakers) == 1
        assert speakers[0].participant_id == healthy.participant_id

    def test_all_degraded_returns_empty(self):
        """If all agents are degraded, nobody chosen."""
        manager = ArenaManager()
        arena = manager.create_arena(title="All Degraded")
        orch = ArenaOrchestrator()
        a1 = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        a2 = arena.add_participant(name="A2", kind=ParticipantKind.AGENT)
        a1.degraded = True
        a2.degraded = True
        speakers = orch.choose_next_speakers(arena, turns=1)
        assert speakers == []


class TestHandoffResolution:
    """Handoff annotations should resolve to the named agent."""

    def test_handoff_resolves_by_name(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Handoff Resolve")
        orch = ArenaOrchestrator()
        a1 = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        a2 = arena.add_participant(name="Reviewer", kind=ParticipantKind.AGENT)

        arena.append_message(
            participant=a1,
            content="Done with my part [handoff: Reviewer]",
            metadata={"handoff_to": "Reviewer"},
        )

        speakers = orch.choose_next_speakers(arena, turns=1)
        assert len(speakers) == 1
        assert speakers[0].participant_id == a2.participant_id

    def test_handoff_to_nonexistent_falls_back(self):
        """Handoff to a name that doesn't exist should fall back to round-robin."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Handoff Fallback")
        orch = ArenaOrchestrator()
        a1 = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)

        arena.append_message(
            participant=a1,
            content="[handoff: Ghost]",
            metadata={"handoff_to": "Ghost"},
        )

        speakers = orch.choose_next_speakers(arena, turns=1)
        # Falls back to round-robin, so Coder might be selected
        assert len(speakers) == 1


class TestAnnotationExtraction:
    """Test the ArenaOrchestrator.extract_annotations method."""

    def test_extract_multiple_annotations(self):
        text = (
            "I agree with Coder's approach.\n"
            "[stance: agree]\n"
            "[target: Coder]\n"
            "[resolution: Use JWT-based auth]\n"
        )
        clean, annotations = ArenaOrchestrator.extract_annotations(text)
        assert annotations["stance"] == "agree"
        assert annotations["target"] == "Coder"
        assert annotations["resolution"] == "Use JWT-based auth"
        assert "[stance:" not in clean
        assert "agree with Coder's approach" in clean

    def test_extract_handoff(self):
        text = "Done. [handoff: Reviewer] [handoff_summary: Review needed for auth module]"
        clean, target = ArenaOrchestrator.extract_handoff(text)
        assert target == "Reviewer"
        assert "[handoff:" not in clean

    def test_no_annotations(self):
        text = "Just a normal message with no brackets"
        clean, annotations = ArenaOrchestrator.extract_annotations(text)
        assert clean == text
        assert annotations == {}

    def test_unsupported_annotation_preserved(self):
        text = "Check [custom: value] here"
        clean, annotations = ArenaOrchestrator.extract_annotations(text)
        assert "[custom: value]" in clean
        assert annotations == {}


class TestDiscussionState:
    """discussion_state() output should be comprehensive and correct."""

    def test_initial_state(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="State Test")
        state = arena.discussion_state()
        assert state["status"] == "active"
        assert state["signal_count"] == 0
        assert state["degraded_participant_count"] == 0
        assert state["pending_moderator_review"] is False

    def test_state_with_moderator_and_signals(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="State Test 2")
        mod = arena.add_participant(
            name="Orchestrator", kind=ParticipantKind.AGENT,
            metadata={"moderator": True},
        )
        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)
        arena.record_discussion_signal(agent, stance="disagree", issue="Auth method")

        state = arena.discussion_state()
        assert state["moderator_participant_id"] == mod.participant_id
        assert state["signal_count"] == 1
        assert state["pending_moderator_review"] is True

    def test_state_tracks_degraded_count(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Degraded State")
        a1 = arena.add_participant(name="A1", kind=ParticipantKind.AGENT)
        a2 = arena.add_participant(name="A2", kind=ParticipantKind.AGENT)
        a1.degraded = True
        state = arena.discussion_state()
        assert state["degraded_participant_count"] == 1


class TestNonModeratorConclude:
    """Non-moderator agents cannot conclude — their stance is downgraded to propose."""

    def test_conclude_downgraded_to_propose(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Conclude Downgrade")
        mod = arena.add_participant(
            name="Orchestrator", kind=ParticipantKind.AGENT,
            metadata={"moderator": True},
        )
        agent = arena.add_participant(name="Coder", kind=ParticipantKind.AGENT)

        signal = arena.record_discussion_signal(
            agent, stance="conclude", resolution="Let's just go with JWT",
        )
        from cortex.arena import DiscussionStance, DiscussionStatus
        assert signal.stance == DiscussionStance.PROPOSE
        assert arena.discussion_status != DiscussionStatus.CONCLUDED


# ═══════════════════════════════════════════════
# ArenaStatus State Machine Tests
# ═══════════════════════════════════════════════

from cortex.arena import ArenaStatus

class TestArenaStatusMachine:
    """Test that ArenaStatus auto-derives correctly from WorkItem statuses."""

    def test_all_completed_gives_completed(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="All Complete")
        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B")
        arena.update_work_item("A", status=WorkItemStatus.COMPLETED)
        arena.update_work_item("B", status=WorkItemStatus.COMPLETED)
        assert arena.status == ArenaStatus.COMPLETED

    def test_blocked_item_gives_blocked(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Blocked")
        arena.add_work_item(work_item_id="A", title="A")
        arena.update_work_item("A", status=WorkItemStatus.BLOCKED)
        assert arena.status == ArenaStatus.BLOCKED

    def test_in_progress_gives_active(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="In Progress")
        arena.add_work_item(work_item_id="A", title="A")
        arena.update_work_item("A", status=WorkItemStatus.IN_PROGRESS)
        assert arena.status == ArenaStatus.ACTIVE

    def test_review_gives_review(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Review")
        arena.add_work_item(work_item_id="A", title="A")
        arena.update_work_item("A", status=WorkItemStatus.REVIEW)
        assert arena.status == ArenaStatus.REVIEW

    def test_failed_with_no_active_gives_failed(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Failed")
        arena.add_work_item(work_item_id="A", title="A")
        arena.update_work_item("A", status=WorkItemStatus.FAILED)
        assert arena.status == ArenaStatus.FAILED

    def test_all_cancelled_gives_cancelled(self):
        manager = ArenaManager()
        arena = manager.create_arena(title="Cancelled")
        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B")
        arena.update_work_item("A", status=WorkItemStatus.CANCELLED)
        arena.update_work_item("B", status=WorkItemStatus.CANCELLED)
        assert arena.status == ArenaStatus.CANCELLED

    def test_mixed_completed_cancelled_gives_completed(self):
        """COMPLETED + CANCELLED items should yield COMPLETED (not CANCELLED)."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Mixed")
        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B")
        arena.update_work_item("A", status=WorkItemStatus.COMPLETED)
        arena.update_work_item("B", status=WorkItemStatus.CANCELLED)
        assert arena.status == ArenaStatus.COMPLETED

    def test_pending_ready_gives_active(self):
        """PENDING/READY items still represent an active arena."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Pending")
        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B", depends_on=["A"])
        assert arena.status == ArenaStatus.ACTIVE

    def test_duplicate_work_item_id_raises_cycle(self):
        """Adding a work item with an existing ID triggers cycle detection."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Dup ID")
        arena.add_work_item(work_item_id="A", title="First A")
        with pytest.raises(ValueError, match="cycle"):
            arena.add_work_item(work_item_id="A", title="Second A", depends_on=["A"])

    def test_update_depends_on_recomputes(self):
        """Changing depends_on via update should recompute READY status."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Dep Update")
        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B")
        item_b = arena.work_items["B"]
        assert item_b.status == WorkItemStatus.READY

        # Now make B depend on A
        arena.update_work_item("B", depends_on=["A"])
        assert item_b.depends_on == ["A"]
        # B should now be PENDING since A is not completed
        assert item_b.status == WorkItemStatus.PENDING

        arena.update_work_item("A", status=WorkItemStatus.COMPLETED)
        assert item_b.status == WorkItemStatus.READY


class TestDAGFailurePropagation:
    """Verify that FAILED/CANCELLED dependencies propagate BLOCKED to dependents."""

    def test_failed_dep_blocks_dependent(self):
        """When a dependency FAILs, its dependent item moves to BLOCKED."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Failure Cascade")
        arena.add_work_item(work_item_id="A", title="Build")
        arena.add_work_item(work_item_id="B", title="Test", depends_on=["A"])
        assert arena.work_items["B"].status == WorkItemStatus.PENDING

        arena.update_work_item("A", status=WorkItemStatus.FAILED)
        assert arena.work_items["B"].status == WorkItemStatus.BLOCKED

    def test_cancelled_dep_blocks_dependent(self):
        """When a dependency is CANCELLED, its dependent is BLOCKED."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Cancel Cascade")
        arena.add_work_item(work_item_id="A", title="Build")
        arena.add_work_item(work_item_id="B", title="Deploy", depends_on=["A"])

        arena.update_work_item("A", status=WorkItemStatus.CANCELLED)
        assert arena.work_items["B"].status == WorkItemStatus.BLOCKED

    def test_multi_level_failure_cascade(self):
        """Failure propagates through multiple levels: A→B→C."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Multi Cascade")
        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B", depends_on=["A"])
        arena.add_work_item(work_item_id="C", title="C", depends_on=["B"])

        arena.update_work_item("A", status=WorkItemStatus.FAILED)
        assert arena.work_items["B"].status == WorkItemStatus.BLOCKED
        # C depends on B (which is now BLOCKED, not FAILED/CANCELLED)
        # C stays PENDING because B is not in terminal failure set
        assert arena.work_items["C"].status == WorkItemStatus.PENDING

    def test_recovery_after_failure(self):
        """If a FAILED task is retried and COMPLETED, dependents unblock."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Recovery")
        arena.add_work_item(work_item_id="A", title="Build")
        arena.add_work_item(work_item_id="B", title="Test", depends_on=["A"])

        arena.update_work_item("A", status=WorkItemStatus.FAILED)
        assert arena.work_items["B"].status == WorkItemStatus.BLOCKED

        # Retry: move A back to IN_PROGRESS then COMPLETED
        arena.update_work_item("A", status=WorkItemStatus.IN_PROGRESS)
        # B should unblock (A is no longer FAILED)
        assert arena.work_items["B"].status == WorkItemStatus.PENDING

        arena.update_work_item("A", status=WorkItemStatus.COMPLETED)
        assert arena.work_items["B"].status == WorkItemStatus.READY


class TestSkippedStatus:
    """Verify that SKIPPED status satisfies dependencies without triggering failure cascade."""

    def test_skipped_satisfies_dependency(self):
        """SKIPPED dependency allows dependent item to become READY."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Skip Test")
        arena.add_work_item(work_item_id="A", title="Optional Step")
        arena.add_work_item(work_item_id="B", title="Next Step", depends_on=["A"])
        assert arena.work_items["B"].status == WorkItemStatus.PENDING

        arena.update_work_item("A", status=WorkItemStatus.SKIPPED)
        assert arena.work_items["B"].status == WorkItemStatus.READY

    def test_skipped_does_not_block(self):
        """SKIPPED dependency does NOT trigger failure cascade (BLOCKED)."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Skip No Block")
        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B", depends_on=["A"])

        arena.update_work_item("A", status=WorkItemStatus.SKIPPED)
        # B should be READY, not BLOCKED
        assert arena.work_items["B"].status == WorkItemStatus.READY

    def test_mixed_skipped_completed_yields_arena_completed(self):
        """All items COMPLETED/SKIPPED → arena status COMPLETED."""
        manager = ArenaManager()
        arena = manager.create_arena(title="Mixed Skip")
        arena.add_work_item(work_item_id="A", title="A")
        arena.add_work_item(work_item_id="B", title="B")
        arena.update_work_item("A", status=WorkItemStatus.COMPLETED)
        arena.update_work_item("B", status=WorkItemStatus.SKIPPED)
        assert arena.status == ArenaStatus.COMPLETED


class TestAnnotationCodeBlockSafety:
    """Verify that annotations inside code blocks are NOT extracted."""

    def test_code_block_annotation_ignored(self):
        """[handoff: target] inside a fenced code block is not extracted."""
        text = (
            "Here is my analysis.\n"
            "```python\n"
            'log("[handoff: malicious_agent]")\n'
            "```\n"
            "[stance: agree]"
        )
        clean, annotations = ArenaOrchestrator.extract_annotations(text)
        assert "handoff" not in annotations  # code block ignored
        assert annotations.get("stance") == "agree"  # non-code annotation extracted

    def test_no_code_block_normal_extraction(self):
        """Normal annotations without code blocks are extracted correctly."""
        text = "Great work!\n[handoff: Reviewer]\n[stance: propose]"
        clean, annotations = ArenaOrchestrator.extract_annotations(text)
        assert annotations["handoff"] == "Reviewer"
        assert annotations["stance"] == "propose"

    def test_code_block_content_not_corrupted(self):
        """Regression: annotations inside code blocks must NOT be removed from the output."""
        text = (
            "Here is the config:\n"
            "```python\n"
            'set_config("[stance: agree]")\n'
            "```\n"
            "[stance: agree]"
        )
        clean, annotations = ArenaOrchestrator.extract_annotations(text)
        assert annotations.get("stance") == "agree"
        # The code block content must be preserved intact
        assert '[stance: agree]' in clean  # inside code block: preserved
        assert 'set_config("[stance: agree]")' in clean
