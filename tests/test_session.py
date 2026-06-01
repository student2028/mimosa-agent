"""
Tests for cortex/session.py — Session management and state machine.
"""

import threading
import time
import pytest

from cortex.state.session import CascadeRunState, CascadeSession, SessionManager


# ── CascadeRunState state machine ────────────────────────────────────

class TestCascadeRunState:
    """Tests for the state transition logic."""

    def test_enum_values(self):
        assert CascadeRunState.IDLE.value == "idle"
        assert CascadeRunState.RUNNING.value == "running"
        assert CascadeRunState.BUSY.value == "busy"
        assert CascadeRunState.CANCELING.value == "canceling"

    def test_valid_transitions(self):
        assert CascadeRunState.IDLE.can_transition_to(CascadeRunState.RUNNING)
        assert CascadeRunState.RUNNING.can_transition_to(CascadeRunState.BUSY)
        assert CascadeRunState.RUNNING.can_transition_to(CascadeRunState.CANCELING)
        assert CascadeRunState.RUNNING.can_transition_to(CascadeRunState.IDLE)
        assert CascadeRunState.BUSY.can_transition_to(CascadeRunState.RUNNING)
        assert CascadeRunState.BUSY.can_transition_to(CascadeRunState.CANCELING)
        assert CascadeRunState.CANCELING.can_transition_to(CascadeRunState.IDLE)

    def test_invalid_transitions(self):
        assert not CascadeRunState.IDLE.can_transition_to(CascadeRunState.BUSY)
        assert not CascadeRunState.IDLE.can_transition_to(CascadeRunState.CANCELING)
        assert not CascadeRunState.CANCELING.can_transition_to(CascadeRunState.RUNNING)
        assert not CascadeRunState.CANCELING.can_transition_to(CascadeRunState.BUSY)
        assert not CascadeRunState.BUSY.can_transition_to(CascadeRunState.IDLE)

    def test_self_transition_invalid(self):
        for state in CascadeRunState:
            assert not state.can_transition_to(state)


# ── CascadeSession ───────────────────────────────────────────────────

class TestCascadeSession:
    """Tests for session lifecycle and events."""

    def test_create_defaults(self):
        s = CascadeSession(cascade_id="test-123")
        assert s.cascade_id == "test-123"
        assert s.state == CascadeRunState.IDLE
        assert s.turn_count == 0
        assert s.history == []
        assert s.all_steps == []

    def test_touch(self):
        s = CascadeSession(cascade_id="t")
        old = s.last_active
        time.sleep(0.01)
        s.touch()
        assert s.last_active > old

    def test_transition_valid(self):
        s = CascadeSession(cascade_id="t")
        assert s.transition_to(CascadeRunState.RUNNING)
        assert s.state == CascadeRunState.RUNNING

    def test_transition_invalid(self):
        s = CascadeSession(cascade_id="t")
        assert not s.transition_to(CascadeRunState.BUSY)  # IDLE→BUSY invalid
        assert s.state == CascadeRunState.IDLE  # unchanged

    def test_cancel_request(self):
        s = CascadeSession(cascade_id="t")
        assert not s.is_cancel_requested
        s.request_cancel()
        assert s.is_cancel_requested
        s.clear_cancel()
        assert not s.is_cancel_requested

    def test_idle_seconds(self):
        s = CascadeSession(cascade_id="t")
        assert s.idle_seconds() >= 0
        assert s.idle_seconds() < 1  # just created

    def test_append_steps(self):
        s = CascadeSession(cascade_id="t")
        s.append_steps(["step1", "step2"])
        s.append_steps(["step3"])
        assert s.all_steps == ["step1", "step2", "step3"]

    def test_push_and_get_events(self):
        s = CascadeSession(cascade_id="t")
        s.push_event("text", "hello")
        s.push_event("tool_call", {"name": "test"})
        s.push_event("done", "")

        events, next_idx, done = s.get_buffered_events(0)
        assert len(events) == 3
        assert next_idx == 3
        assert done is True
        assert events[0] == ("text", "hello")

    def test_get_buffered_events_partial(self):
        s = CascadeSession(cascade_id="t")
        s.push_event("text", "a")
        s.push_event("text", "b")

        events, next_idx, done = s.get_buffered_events(0)
        assert len(events) == 2
        assert done is False  # no "done" event yet

        events2, next_idx2, done2 = s.get_buffered_events(next_idx)
        assert len(events2) == 0
        assert next_idx2 == 2

    def test_start_new_turn_buffer(self):
        s = CascadeSession(cascade_id="t")
        s.push_event("text", "old")
        s.push_event("done", "")
        s.start_new_turn_buffer()
        events, _, done = s.get_buffered_events(0)
        assert len(events) == 0
        assert done is False

    def test_to_summary(self):
        s = CascadeSession(cascade_id="abc-def-123", title="Test Chat", model="gpt-4")
        s.turn_count = 5
        summary = s.to_summary()
        assert summary["cascade_id"] == "abc-def-123"
        assert summary["title"] == "Test Chat"
        assert summary["model"] == "gpt-4"
        assert summary["turn_count"] == 5
        assert summary["state"] == "idle"
        assert "idle_seconds" in summary

    def test_to_summary_default_title(self):
        s = CascadeSession(cascade_id="abc-def-123")
        summary = s.to_summary()
        assert summary["title"] == "Cascade abc-def-"  # first 8 chars


# ── SessionManager ────────────────────────────────────────────────────

class TestSessionManager:
    """Tests for the session manager."""

    def test_create_manager(self):
        sm = SessionManager(max_sessions=10)
        assert len(sm._sessions) == 0

    def test_get_or_create_session(self):
        sm = SessionManager(max_sessions=10)
        s = sm.get_or_create("test-1")
        assert s.cascade_id == "test-1"
        assert s.state == CascadeRunState.IDLE

    def test_get_existing_session(self):
        sm = SessionManager(max_sessions=10)
        s1 = sm.get_or_create("test-1")
        s2 = sm.get_or_create("test-1")
        assert s1 is s2

    def test_list_sessions(self):
        sm = SessionManager(max_sessions=10)
        sm.get_or_create("a")
        sm.get_or_create("b")
        sessions = sm.list_sessions()
        assert len(sessions) == 2

    def test_get_session(self):
        sm = SessionManager(max_sessions=10)
        sm.get_or_create("x")
        assert sm.get_session("x") is not None
        assert sm.get_session("y") is None

    def test_start_session(self):
        sm = SessionManager(max_sessions=10)
        s = sm.get_or_create("t")
        ok = sm.start_session("t")
        assert ok is True
        assert s.state == CascadeRunState.RUNNING

    def test_start_invalid_session(self):
        sm = SessionManager(max_sessions=10)
        ok = sm.start_session("nonexistent")
        assert ok is False

    def test_finish_session(self):
        sm = SessionManager(max_sessions=10)
        s = sm.get_or_create("t")
        sm.start_session("t")
        sm.finish_session("t")
        assert s.state == CascadeRunState.IDLE

    def test_delete_session(self):
        sm = SessionManager(max_sessions=10)
        sm.get_or_create("d")
        sm.delete_session("d")
        assert sm.get_session("d") is None

    def test_active_count(self):
        sm = SessionManager(max_sessions=10)
        sm.get_or_create("a")
        sm.get_or_create("b")
        assert sm.active_count == 0  # all idle
        sm.start_session("a")
        assert sm.active_count == 1

    def test_total_count(self):
        sm = SessionManager(max_sessions=10)
        assert sm.total_count == 0
        sm.get_or_create("a")
        sm.get_or_create("b")
        assert sm.total_count == 2

    def test_cancel_session(self):
        sm = SessionManager(max_sessions=10)
        s = sm.get_or_create("c")
        sm.start_session("c")
        ok = sm.cancel_session("c")
        assert ok is True
        assert s.state == CascadeRunState.CANCELING

    def test_full_lifecycle(self):
        sm = SessionManager(max_sessions=10)
        s = sm.get_or_create("life")
        assert s.state == CascadeRunState.IDLE
        sm.start_session("life")
        assert s.state == CascadeRunState.RUNNING
        sm.finish_session("life")
        assert s.state == CascadeRunState.IDLE


class TestCascadeSessionAdvanced:
    """Advanced session tests."""

    def test_buffer_status(self):
        s = CascadeSession(cascade_id="t")
        count, done = s.buffer_status()
        assert count == 0
        assert done is False
        s.push_event("text", "x")
        s.push_event("done", "")
        count, done = s.buffer_status()
        assert count == 2
        assert done is True

    def test_multiple_turn_buffers(self):
        s = CascadeSession(cascade_id="t")
        s.push_event("text", "turn1")
        s.push_event("done", "")
        s.start_new_turn_buffer()
        s.push_event("text", "turn2")
        events, _, _ = s.get_buffered_events(0)
        assert len(events) == 1
        assert events[0] == ("text", "turn2")

    def test_mode_and_model(self):
        s = CascadeSession(cascade_id="t", mode="chat", model="claude-4")
        assert s.mode == "chat"
        assert s.model == "claude-4"
        summary = s.to_summary()
        assert summary["mode"] == "chat"
        assert summary["model"] == "claude-4"

    def test_agent_id(self):
        s = CascadeSession(cascade_id="t", agent_id="einstein")
        assert s.agent_id == "einstein"
        assert s.to_summary()["agent_id"] == "einstein"

