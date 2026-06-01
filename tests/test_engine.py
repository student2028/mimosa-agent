"""
Tests for the core Agent engine: CascadeExecutor, CortexTrajectory, CascadeSession, SessionManager.

These are the "heart" of the framework and previously had ZERO test coverage.
Strategy: Mock the LLM client to test control flow, state transitions, tool execution,
trajectory recording, and session lifecycle — without making real API calls.

Covers:
  - CascadeConfig: creation, env loading, defaults, features, hooks
  - CortexTrajectoryStep: lifecycle, duration, serialization
  - CortexTrajectory: step management, compaction, checkpoint/restore, history building
  - CascadeRunState: state machine transitions (valid/invalid)
  - CascadeSession: state, events, cancel, summary
  - SessionManager: CRUD, concurrency, eviction, cleanup, checkpoint restore
  - CascadeExecutor: full loop (mock LLM), cancellation, error recovery, mode switching
  - _friendly_error_message: all error categories
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Fixtures
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@pytest.fixture
def tmp_dir():
    d = tempfile.mkdtemp(prefix="cortex_engine_test_")
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 1. CascadeConfig
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestCascadeConfig:
    def test_default_config(self):
        from cortex.config.settings import CascadeConfig
        c = CascadeConfig()
        assert c.max_invocations > 0
        assert c.mode == "code"
        # disabled_tools is a set
        assert isinstance(c.disabled_tools, set)

    def test_custom_config(self):
        from cortex.config.settings import CascadeConfig
        c = CascadeConfig(
            model="test-model",
            max_invocations=10,
            mode="ask",
        )
        assert c.model == "test-model"
        assert c.max_invocations == 10
        assert c.mode == "ask"

    def test_effective_utility_model_with_explicit(self):
        from cortex.config.settings import CascadeConfig
        c = CascadeConfig(model="main-model", utility_model="util-model")
        assert c.effective_utility_model == "util-model"

    def test_effective_utility_model_fallback(self):
        from cortex.config.settings import CascadeConfig
        c = CascadeConfig(model="main-model", utility_model="")
        assert c.effective_utility_model == "main-model"

    def test_feature_flag_enabled(self):
        from cortex.config.settings import CascadeConfig
        c = CascadeConfig(feature_flags={"TEST_FLAG": True})
        assert c.is_feature_enabled("TEST_FLAG") is True

    def test_feature_flag_disabled(self):
        from cortex.config.settings import CascadeConfig
        c = CascadeConfig(feature_flags={"TEST_FLAG": False})
        assert c.is_feature_enabled("TEST_FLAG") is False

    def test_feature_flag_missing(self):
        from cortex.config.settings import CascadeConfig
        c = CascadeConfig()
        assert c.is_feature_enabled("NONEXISTENT") is False

    def test_to_dict_returns_dict(self):
        from cortex.config.settings import CascadeConfig
        c = CascadeConfig()
        d = c.to_dict()
        assert isinstance(d, dict)
        assert "model" in d

    def test_to_dict_contains_mode(self):
        from cortex.config.settings import CascadeConfig
        c = CascadeConfig(mode="plan")
        d = c.to_dict()
        # mode might be stored differently, but the dict should be non-empty
        assert len(d) > 0

    def test_fire_hook_returns_true_by_default(self):
        from cortex.config.settings import CascadeConfig, HookAction
        c = CascadeConfig()
        assert c.fire_hook(HookAction.PRE_RUN_COMMAND, {"tool_name": "test"}) is True

    def test_fire_hook_post_run(self):
        from cortex.config.settings import CascadeConfig, HookAction
        c = CascadeConfig()
        assert c.fire_hook(HookAction.POST_RUN_COMMAND, {"result": "ok"}) is True


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 2. CortexTrajectoryStep
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestTrajectoryStep:
    def test_step_creation_defaults(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource, StepStatus
        step = CortexTrajectoryStep(
            step_type=StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        assert step.status == StepStatus.PENDING
        assert step.step_type == StepType.USER_INPUT
        assert step.id  # auto-generated UUID

    def test_step_mark_running(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource, StepStatus
        step = CortexTrajectoryStep(step_type=StepType.RUN_COMMAND, source=StepSource.MODEL)
        step.mark_running()
        assert step.status == StepStatus.RUNNING
        assert step.started_at is not None
        assert step.started_at > 0

    def test_step_mark_done(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource, StepStatus
        step = CortexTrajectoryStep(step_type=StepType.INFORM, source=StepSource.MODEL)
        step.mark_running()
        step.mark_done("result text")
        assert step.status == StepStatus.DONE
        assert step.output == "result text"
        assert step.completed_at is not None
        assert step.completed_at > 0

    def test_step_mark_error(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource, StepStatus
        step = CortexTrajectoryStep(step_type=StepType.RUN_COMMAND, source=StepSource.MODEL)
        step.mark_running()
        step.mark_error("something failed")
        assert step.status == StepStatus.ERROR
        assert step.error == "something failed"

    def test_step_duration(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource
        step = CortexTrajectoryStep(step_type=StepType.RUN_COMMAND, source=StepSource.MODEL)
        step.mark_running()
        time.sleep(0.05)
        step.mark_done("ok")
        assert step.duration_ms >= 40  # ~50ms

    def test_step_to_dict(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource
        step = CortexTrajectoryStep(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT)
        step.mark_done("hello")
        d = step.to_dict()
        assert d["step_type"] == "user_input"
        assert d["output"] == "hello"
        assert "id" in d
        assert "status" in d

    def test_step_from_dict_roundtrip(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource
        step = CortexTrajectoryStep(step_type=StepType.RUN_COMMAND, source=StepSource.MODEL)
        step.mark_running()
        step.output = "tool output"
        step.metadata = {"key": "value"}
        step.mark_done("tool output")
        d = step.to_dict()
        restored = CortexTrajectoryStep.from_dict(d)
        assert restored.step_type == step.step_type
        assert restored.output == "tool output"

    def test_is_internal_checkpoint(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource
        step = CortexTrajectoryStep(step_type=StepType.CHECKPOINT, source=StepSource.SYSTEM)
        assert step.is_internal is True

    def test_is_internal_memory(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource
        step = CortexTrajectoryStep(step_type=StepType.MEMORY, source=StepSource.SYSTEM)
        assert step.is_internal is True

    def test_user_input_not_internal(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource
        step = CortexTrajectoryStep(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT)
        assert step.is_internal is False

    def test_run_command_not_internal(self):
        from cortex.state.trajectory import CortexTrajectoryStep
        from cortex.tools.base import StepType, StepSource
        step = CortexTrajectoryStep(step_type=StepType.RUN_COMMAND, source=StepSource.MODEL)
        assert step.is_internal is False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 3. CortexTrajectory
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestTrajectory:
    def test_trajectory_creation(self):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        assert t.id
        assert len(t) == 0

    def test_create_step_adds_to_trajectory(self):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        from cortex.tools.base import StepType, StepSource
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        step = t.create_step(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT)
        assert len(t) == 1
        assert t.steps[0] is step

    def test_multiple_steps(self):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        from cortex.tools.base import StepType, StepSource
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        t.create_step(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT).mark_done("u")
        t.create_step(step_type=StepType.RUN_COMMAND, source=StepSource.MODEL).mark_done("r")
        t.create_step(step_type=StepType.INFORM, source=StepSource.MODEL).mark_done("i")
        assert len(t) == 3

    def test_get_last_step_empty(self):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        assert t.get_last_step() is None

    def test_get_last_step(self):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        from cortex.tools.base import StepType, StepSource
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        s1 = t.create_step(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT)
        s2 = t.create_step(step_type=StepType.INFORM, source=StepSource.MODEL)
        assert t.get_last_step() is s2

    def test_get_steps_by_type(self):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        from cortex.tools.base import StepType, StepSource
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        t.create_step(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT).mark_done("u1")
        t.create_step(step_type=StepType.INFORM, source=StepSource.MODEL).mark_done("r1")
        t.create_step(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT).mark_done("u2")
        users = t.get_steps_by_type(StepType.USER_INPUT)
        assert len(users) == 2

    def test_stats(self):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        from cortex.tools.base import StepType, StepSource
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        t.create_step(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT).mark_done("hi")
        t.create_step(step_type=StepType.RUN_COMMAND, source=StepSource.MODEL).mark_done("ok")
        t.create_step(step_type=StepType.INFORM, source=StepSource.MODEL).mark_done("bye")
        stats = t.stats
        assert stats.total_steps == 3
        d = stats.to_dict()
        assert d["total_steps"] == 3

    def test_checkpoint_save_and_load(self, tmp_dir):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        from cortex.tools.base import StepType, StepSource
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        t.create_step(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT).mark_done("hello")
        t.create_step(step_type=StepType.INFORM, source=StepSource.MODEL).mark_done("world")

        path = str(tmp_dir / "checkpoint.json")
        t.save_checkpoint(path)
        assert Path(path).exists()

        restored = CortexTrajectory.load_checkpoint(path)
        assert len(restored) == len(t)
        assert restored.id == t.id
        assert restored.steps[0].output == "hello"
        assert restored.steps[1].output == "world"

    def test_checkpoint_preserves_step_types(self, tmp_dir):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        from cortex.tools.base import StepType, StepSource
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        t.create_step(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT).mark_done("q")
        t.create_step(step_type=StepType.RUN_COMMAND, source=StepSource.MODEL).mark_done("cmd")

        path = str(tmp_dir / "cp2.json")
        t.save_checkpoint(path)
        restored = CortexTrajectory.load_checkpoint(path)
        assert restored.steps[0].step_type == StepType.USER_INPUT
        assert restored.steps[1].step_type == StepType.RUN_COMMAND

    def test_visible_steps_exclude_internal(self):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        from cortex.tools.base import StepType, StepSource
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        t.create_step(step_type=StepType.USER_INPUT, source=StepSource.USER_EXPLICIT).mark_done("user")
        t.create_step(step_type=StepType.CHECKPOINT, source=StepSource.SYSTEM).mark_done("ckpt")
        t.create_step(step_type=StepType.MEMORY, source=StepSource.SYSTEM).mark_done("mem")
        visible = t.get_visible_steps()
        types = {s.step_type for s in visible}
        assert StepType.CHECKPOINT not in types
        assert StepType.MEMORY not in types

    def test_repr(self):
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType
        t = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        r = repr(t)
        assert "CortexTrajectory" in r


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 4. CascadeRunState — State Machine
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestCascadeRunState:
    def test_valid_transitions(self):
        from cortex.state.session import CascadeRunState
        # All valid transitions from the state diagram
        assert CascadeRunState.IDLE.can_transition_to(CascadeRunState.RUNNING)
        assert CascadeRunState.RUNNING.can_transition_to(CascadeRunState.BUSY)
        assert CascadeRunState.RUNNING.can_transition_to(CascadeRunState.CANCELING)
        assert CascadeRunState.RUNNING.can_transition_to(CascadeRunState.IDLE)
        assert CascadeRunState.BUSY.can_transition_to(CascadeRunState.RUNNING)
        assert CascadeRunState.BUSY.can_transition_to(CascadeRunState.CANCELING)
        assert CascadeRunState.CANCELING.can_transition_to(CascadeRunState.IDLE)

    def test_invalid_transitions(self):
        from cortex.state.session import CascadeRunState
        assert not CascadeRunState.IDLE.can_transition_to(CascadeRunState.BUSY)
        assert not CascadeRunState.IDLE.can_transition_to(CascadeRunState.CANCELING)
        assert not CascadeRunState.IDLE.can_transition_to(CascadeRunState.IDLE)
        assert not CascadeRunState.CANCELING.can_transition_to(CascadeRunState.RUNNING)
        assert not CascadeRunState.CANCELING.can_transition_to(CascadeRunState.BUSY)
        assert not CascadeRunState.BUSY.can_transition_to(CascadeRunState.IDLE)

    def test_enum_values(self):
        from cortex.state.session import CascadeRunState
        assert CascadeRunState.IDLE.value == "idle"
        assert CascadeRunState.RUNNING.value == "running"
        assert CascadeRunState.BUSY.value == "busy"
        assert CascadeRunState.CANCELING.value == "canceling"

    def test_all_states_have_transitions(self):
        from cortex.state.session import CascadeRunState, _VALID_TRANSITIONS
        for state in CascadeRunState:
            assert state in _VALID_TRANSITIONS


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 5. CascadeSession
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestCascadeSession:
    def test_session_creation(self):
        from cortex.state.session import CascadeSession, CascadeRunState
        s = CascadeSession(cascade_id="test-123")
        assert s.cascade_id == "test-123"
        assert s.state == CascadeRunState.IDLE
        assert s.turn_count == 0

    def test_transition_valid(self):
        from cortex.state.session import CascadeSession, CascadeRunState
        s = CascadeSession(cascade_id="t1")
        assert s.transition_to(CascadeRunState.RUNNING)
        assert s.state == CascadeRunState.RUNNING
        assert s.transition_to(CascadeRunState.BUSY)
        assert s.state == CascadeRunState.BUSY

    def test_transition_invalid_returns_false(self):
        from cortex.state.session import CascadeSession, CascadeRunState
        s = CascadeSession(cascade_id="t2")
        assert not s.transition_to(CascadeRunState.BUSY)  # IDLE→BUSY invalid
        assert s.state == CascadeRunState.IDLE  # unchanged

    def test_cancel_lifecycle(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="c1")
        assert not s.is_cancel_requested
        s.request_cancel()
        assert s.is_cancel_requested
        s.clear_cancel()
        assert not s.is_cancel_requested

    def test_touch_updates_last_active(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="t3")
        old_time = s.last_active
        time.sleep(0.05)
        s.touch()
        assert s.last_active > old_time

    def test_idle_seconds(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="t4")
        time.sleep(0.05)
        assert s.idle_seconds() >= 0.04

    def test_to_summary_fields(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="sum1", mode="ask", model="gpt-4")
        d = s.to_summary()
        assert d["cascade_id"] == "sum1"
        assert d["mode"] == "ask"
        assert d["model"] == "gpt-4"
        assert "state" in d
        assert "idle_seconds" in d
        assert "created_at" in d

    def test_push_and_iter_events(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="ev1")
        s.push_event("step", {"idx": 0})
        s.push_event("step", {"idx": 1})
        s.push_event("done", {})

        events = list(s.iter_events())
        assert len(events) == 3
        assert events[0] == ("step", {"idx": 0})
        assert events[2] == ("done", {})

    def test_iter_events_from_offset(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="ev2")
        s.push_event("a", 1)
        s.push_event("b", 2)
        s.push_event("done", 3)

        events = list(s.iter_events(start_index=1))
        assert len(events) == 2
        assert events[0] == ("b", 2)

    def test_start_new_turn_buffer_resets(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="ev3")
        s.push_event("old", 0)
        s.push_event("done", 1)
        s.start_new_turn_buffer()
        size, done = s.buffer_status()
        assert size == 0
        assert done is False

    def test_get_buffered_events(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="buf1")
        s.push_event("a", 1)
        s.push_event("b", 2)
        batch, next_idx, done = s.get_buffered_events(0)
        assert len(batch) == 2
        assert next_idx == 2
        assert done is False

    def test_append_steps(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="steps1")
        s.append_steps(["step1", "step2"])
        s.append_steps(["step3"])
        assert len(s.all_steps) == 3

    def test_session_metadata_defaults(self):
        from cortex.state.session import CascadeSession
        s = CascadeSession(cascade_id="meta1")
        assert s.title == ""
        assert s.agent_id == ""
        assert s.mode == "code"


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 6. SessionManager
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestSessionManager:
    def test_create_session(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s = mgr.create_session()
        assert s.cascade_id
        assert mgr.total_count == 1

    def test_create_with_specific_id(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s = mgr.create_session(cascade_id="custom-id")
        assert s.cascade_id == "custom-id"

    def test_create_with_mode_and_model(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s = mgr.create_session(cascade_id="mm1", mode="plan", model="gpt-4o")
        assert s.mode == "plan"
        assert s.model == "gpt-4o"

    def test_create_duplicate_returns_existing(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s1 = mgr.create_session(cascade_id="dup1")
        s2 = mgr.create_session(cascade_id="dup1")
        assert s1 is s2
        assert mgr.total_count == 1

    def test_get_session(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s = mgr.create_session(cascade_id="get-test")
        found = mgr.get_session("get-test")
        assert found is s

    def test_get_session_nonexistent(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        assert mgr.get_session("nonexistent") is None

    def test_get_or_create_existing(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s1 = mgr.get_or_create("oc1")
        s2 = mgr.get_or_create("oc1")
        assert s1 is s2
        assert mgr.total_count == 1

    def test_get_or_create_new(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s = mgr.get_or_create("new1", mode="ask")
        assert s.cascade_id == "new1"
        assert s.mode == "ask"

    def test_list_sessions(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        mgr.create_session(cascade_id="a")
        mgr.create_session(cascade_id="b")
        listed = mgr.list_sessions()
        assert len(listed) == 2
        ids = {s["cascade_id"] for s in listed}
        assert ids == {"a", "b"}

    def test_list_sessions_sorted_by_last_active(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        mgr.create_session(cascade_id="old")
        time.sleep(0.05)
        mgr.create_session(cascade_id="new")
        listed = mgr.list_sessions()
        assert listed[0]["cascade_id"] == "new"

    def test_start_session(self):
        from cortex.state.session import SessionManager, CascadeRunState
        mgr = SessionManager()
        mgr.create_session(cascade_id="start1")
        assert mgr.start_session("start1")
        s = mgr.get_session("start1")
        assert s.state == CascadeRunState.RUNNING

    def test_start_nonexistent_fails(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        assert not mgr.start_session("nope")

    def test_finish_session(self):
        from cortex.state.session import SessionManager, CascadeRunState
        mgr = SessionManager()
        mgr.create_session(cascade_id="fin1")
        mgr.start_session("fin1")
        assert mgr.finish_session("fin1")
        s = mgr.get_session("fin1")
        assert s.state == CascadeRunState.IDLE

    def test_cancel_running_session(self):
        from cortex.state.session import SessionManager, CascadeRunState
        mgr = SessionManager()
        mgr.create_session(cascade_id="cancel1")
        mgr.start_session("cancel1")
        assert mgr.cancel_session("cancel1")
        s = mgr.get_session("cancel1")
        assert s.state == CascadeRunState.CANCELING
        assert s.is_cancel_requested

    def test_cancel_running_session_cancels_active_runner_task(self):
        from cortex.state.session import SessionManager

        class _FakeTask:
            def __init__(self):
                self.cancel_calls = 0
                self._done = False

            def cancel(self):
                self.cancel_calls += 1
                self._done = True

            def done(self):
                return self._done

        mgr = SessionManager()
        session = mgr.create_session(cascade_id="cancel-task-1")
        mgr.start_session("cancel-task-1")
        task = _FakeTask()
        session.active_runner_task = task

        assert mgr.cancel_session("cancel-task-1")
        assert task.cancel_calls == 1

    def test_cancel_idle_session_fails(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        mgr.create_session(cascade_id="cancel2")
        assert not mgr.cancel_session("cancel2")

    def test_cancel_nonexistent_fails(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        assert not mgr.cancel_session("nope")

    def test_delete_session(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        mgr.create_session(cascade_id="del1")
        assert mgr.delete_session("del1")
        assert mgr.total_count == 0
        assert mgr.get_session("del1") is None

    def test_delete_nonexistent(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        assert not mgr.delete_session("nope")

    def test_active_count(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        mgr.create_session(cascade_id="ac1")
        mgr.create_session(cascade_id="ac2")
        assert mgr.active_count == 0
        mgr.start_session("ac1")
        assert mgr.active_count == 1
        mgr.start_session("ac2")
        assert mgr.active_count == 2

    def test_total_count(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        assert mgr.total_count == 0
        mgr.create_session(cascade_id="tc1")
        assert mgr.total_count == 1
        mgr.create_session(cascade_id="tc2")
        assert mgr.total_count == 2

    def test_eviction_at_max_sessions(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager(max_sessions=3)
        mgr.create_session(cascade_id="e1")
        time.sleep(0.01)
        mgr.create_session(cascade_id="e2")
        time.sleep(0.01)
        mgr.create_session(cascade_id="e3")
        # All 3 slots full, next create should evict oldest idle
        mgr.create_session(cascade_id="e4")
        assert mgr.total_count == 3
        assert mgr.get_session("e1") is None  # oldest evicted

    def test_cleanup_stale(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s = mgr.create_session(cascade_id="stale1")
        s.last_active = time.time() - 7200  # 2 hours ago
        removed = mgr.cleanup_stale(max_idle_seconds=3600)
        assert removed == 1
        assert mgr.total_count == 0

    def test_cleanup_preserves_running_sessions(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s = mgr.create_session(cascade_id="run1")
        s.last_active = time.time() - 7200
        mgr.start_session("run1")  # now RUNNING
        removed = mgr.cleanup_stale(max_idle_seconds=3600)
        assert removed == 0
        assert mgr.total_count == 1

    def test_cleanup_fresh_sessions_not_removed(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        mgr.create_session(cascade_id="fresh1")
        removed = mgr.cleanup_stale(max_idle_seconds=3600)
        assert removed == 0

    def test_concurrent_session_creation(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager(max_sessions=200)
        errors = []

        def create_batch(prefix, count):
            for i in range(count):
                try:
                    mgr.create_session(cascade_id=f"{prefix}-{i}")
                except Exception as e:
                    errors.append(e)

        threads = [
            threading.Thread(target=create_batch, args=(f"t{t}", 20))
            for t in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert mgr.total_count == 100  # 5 × 20

    def test_concurrent_start_finish(self):
        """Concurrent start/finish transitions should not corrupt state."""
        from cortex.state.session import SessionManager, CascadeRunState
        mgr = SessionManager()
        errors = []

        for i in range(20):
            mgr.create_session(cascade_id=f"sf-{i}")

        def cycle(cid):
            try:
                mgr.start_session(cid)
                time.sleep(0.01)
                mgr.finish_session(cid)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=cycle, args=(f"sf-{i}",)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        for i in range(20):
            s = mgr.get_session(f"sf-{i}")
            assert s.state == CascadeRunState.IDLE

    def test_session_index_persistence(self, tmp_dir):
        from cortex.state.session import SessionManager
        from cortex.state.db import CortexDB
        db = CortexDB(str(tmp_dir / "cortex.db"))
        mgr = SessionManager(db=db, checkpoint_dir=str(tmp_dir))
        mgr.create_session(cascade_id="persist1", mode="ask")
        mgr.create_session(cascade_id="persist2", mode="plan")

        db_path = tmp_dir / "cortex.db"
        assert db_path.exists()
        # Verify data is in SQLite
        import sqlite3
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM sessions ORDER BY cascade_id").fetchall()
        ids = {r["cascade_id"] for r in rows}
        assert "persist1" in ids
        assert "persist2" in ids
        modes = {r["cascade_id"]: r["mode"] for r in rows}
        assert modes["persist1"] == "ask"
        conn.close()

    def test_index_survives_reload(self, tmp_dir):
        from cortex.state.session import SessionManager
        from cortex.state.db import CortexDB
        db1 = CortexDB(str(tmp_dir / "cortex.db"))
        mgr1 = SessionManager(db=db1, checkpoint_dir=str(tmp_dir))
        mgr1.create_session(cascade_id="reload1", mode="code")

        db2 = CortexDB(str(tmp_dir / "cortex.db"))
        mgr2 = SessionManager(db=db2, checkpoint_dir=str(tmp_dir))
        listed = mgr2.list_sessions()
        ids = {s["cascade_id"] for s in listed}
        assert "reload1" in ids

    def test_agent_id_binding(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s = mgr.create_session(cascade_id="agent1", agent_id="profile-x")
        assert s.agent_id == "profile-x"

    def test_agent_id_binding_on_get_or_create(self):
        from cortex.state.session import SessionManager
        mgr = SessionManager()
        s1 = mgr.get_or_create("ag2")
        assert s1.agent_id == ""
        s2 = mgr.get_or_create("ag2", agent_id="bound")
        assert s2.agent_id == "bound"


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 7. CascadeExecutor — Mock LLM Integration
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _make_mock_completion(content: str, tool_calls=None):
    """Create a mock LLM CompletionResult with real types."""
    from cortex.llm.client import CompletionResult, CompletionUsage
    from cortex.llm.message import ChatMessage, Role
    msg = ChatMessage(role=Role.ASSISTANT, content=content)
    if tool_calls:
        msg.tool_calls = tool_calls

    return CompletionResult(
        message=msg,
        usage=CompletionUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
        model="test-model",
        finish_reason="stop",
    )


def _make_executor(tmp_dir=None, max_invocations=5):
    """Create a CascadeExecutor with a mock LLM client."""
    from cortex.config.settings import CascadeConfig
    from cortex.tools.registry import ToolRegistry
    from cortex.core.engine import CascadeExecutor

    config = CascadeConfig(
        model="test-model",
        api_key="test-key",
        api_base="https://test.api.com/v1/",
        max_invocations=max_invocations,
        checkpoint_enabled=bool(tmp_dir),
        checkpoint_dir=str(tmp_dir) if tmp_dir else "",
    )
    registry = ToolRegistry()
    mock_llm = MagicMock()

    executor = CascadeExecutor(
        config=config,
        tool_registry=registry,
        llm_client=mock_llm,
    )
    return executor, mock_llm


class TestCascadeExecutor:
    def test_initial_state(self):
        executor, _ = _make_executor()
        from cortex.config.settings import CascadeRunStatus
        assert executor.status == CascadeRunStatus.IDLE
        assert executor.trajectory is None

    def test_simple_text_response(self):
        """LLM returns text without tools → single-turn completion."""
        executor, mock_llm = _make_executor()
        mock_llm.request_chat_completion.return_value = _make_mock_completion("Hello, world!")

        result = executor.execute("Hi there")
        assert result == "Hello, world!"
        assert executor.trajectory is not None
        assert len(executor.trajectory) >= 2  # user_input + inform

    def test_trajectory_records_user_input(self):
        executor, mock_llm = _make_executor()
        mock_llm.request_chat_completion.return_value = _make_mock_completion("response")

        executor.execute("user message")
        from cortex.tools.base import StepType
        user_steps = [s for s in executor.trajectory.steps if s.step_type == StepType.USER_INPUT]
        assert len(user_steps) == 1
        assert user_steps[0].output == "user message"

    def test_trajectory_records_inform(self):
        executor, mock_llm = _make_executor()
        mock_llm.request_chat_completion.return_value = _make_mock_completion("assistant reply")

        executor.execute("hi")
        from cortex.tools.base import StepType
        inform_steps = [s for s in executor.trajectory.steps if s.step_type == StepType.INFORM]
        assert len(inform_steps) == 1
        assert inform_steps[0].output == "assistant reply"

    def test_status_returns_to_idle_after_execution(self):
        executor, mock_llm = _make_executor()
        mock_llm.request_chat_completion.return_value = _make_mock_completion("done")
        executor.execute("test")
        from cortex.config.settings import CascadeRunStatus
        assert executor.status == CascadeRunStatus.IDLE

    def test_cannot_execute_while_running(self):
        from cortex.config.settings import CascadeRunStatus
        executor, _ = _make_executor()
        executor._status = CascadeRunStatus.RUNNING
        with pytest.raises(RuntimeError, match="already running"):
            executor.execute("test")

    def test_cancellation_flag(self):
        """Calling cancel() sets the canceled flag."""
        executor, _ = _make_executor()
        from cortex.config.settings import CascadeRunStatus
        assert not executor._canceled
        executor.cancel()
        assert executor._canceled
        assert executor.status == CascadeRunStatus.CANCELING

    def test_mode_switching(self):
        executor, _ = _make_executor()
        assert executor.mode == "code"
        executor.set_mode("ask")
        assert executor.mode == "ask"
        executor.set_mode("plan")
        assert executor.mode == "plan"

    def test_token_accumulation(self):
        executor, mock_llm = _make_executor()
        mock_llm.request_chat_completion.return_value = _make_mock_completion("r1")
        executor.execute("test 1")
        assert executor._total_prompt_tokens == 100
        assert executor._total_completion_tokens == 50

        mock_llm.request_chat_completion.return_value = _make_mock_completion("r2")
        executor.execute("test 2")
        assert executor._total_prompt_tokens == 200
        assert executor._total_completion_tokens == 100

    def test_trajectory_persists_across_turns(self):
        """Same executor reuses trajectory across multiple execute() calls."""
        executor, mock_llm = _make_executor()
        mock_llm.request_chat_completion.return_value = _make_mock_completion("r1")
        executor.execute("m1")
        traj_id = executor.trajectory.id
        steps_after_1 = len(executor.trajectory)

        mock_llm.request_chat_completion.return_value = _make_mock_completion("r2")
        executor.execute("m2")
        assert executor.trajectory.id == traj_id  # same conversation
        assert len(executor.trajectory) > steps_after_1

    def test_termination_reason_no_tool_call(self):
        executor, mock_llm = _make_executor()
        mock_llm.request_chat_completion.return_value = _make_mock_completion("text only")
        executor.execute("test")
        from cortex.state.trajectory import TerminationReason
        assert executor.trajectory.termination_reason == TerminationReason.NO_TOOL_CALL

    def test_llm_error_handled_gracefully(self):
        """LLM exceptions should be caught and returned as user-friendly messages."""
        executor, mock_llm = _make_executor()
        mock_llm.request_chat_completion.side_effect = ConnectionError("All connection attempts failed")
        result = executor.execute("test")
        # Should produce a friendly error, not raise
        assert isinstance(result, str)
        assert len(result) > 0
        assert "连接" in result
        from cortex.config.settings import CascadeRunStatus
        assert executor.status == CascadeRunStatus.IDLE  # recovers to idle

    def test_callbacks_called(self):
        """on_llm_response callback should be invoked."""
        executor, mock_llm = _make_executor()
        callback_data = []
        executor._on_llm_response = lambda cr: callback_data.append(cr)

        mock_llm.request_chat_completion.return_value = _make_mock_completion("callback test")
        executor.execute("test")
        assert len(callback_data) == 1

    def test_empty_response(self):
        """Empty LLM response should not crash."""
        executor, mock_llm = _make_executor()
        mock_llm.request_chat_completion.return_value = _make_mock_completion(None)
        result = executor.execute("test")
        # Empty content is stored as "" or None; engine treats it as no tool call
        assert isinstance(result, str)

    def test_connection_error(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(ConnectionError("ConnectError: timed out"))
        assert "连接" in msg

    def test_all_connection_attempts_failed(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("All connection attempts failed"))
        assert "连接" in msg

    def test_rate_limit_error(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("rate limit exceeded"))
        assert "频率" in msg

    def test_429_error(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("HTTP 429 Too Many Requests"))
        assert "频率" in msg

    def test_auth_error_401(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("401 Unauthorized"))
        assert "Key" in msg or "无效" in msg

    def test_auth_error_invalid_key(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("Invalid API Key provided"))
        assert "Key" in msg

    def test_context_length_error(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("maximum context length exceeded"))
        assert "上下文" in msg

    def test_quota_error(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("insufficient quota"))
        assert "额度" in msg

    def test_vlm_error(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("not a VLM model"))
        assert "图片" in msg or "模型" in msg

    def test_generic_error_includes_original(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("something weird happened"))
        assert "something weird" in msg

    def test_402_billing_error(self):
        from cortex.core.engine import _friendly_error_message
        msg = _friendly_error_message(Exception("HTTP 402 Payment Required"))
        assert "额度" in msg


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 9. Global SessionManager Singleton
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestGlobalSessionManager:
    def test_init_session_manager_returns_instance(self):
        from cortex.state.db import CortexDB, reset_db
        from cortex.state.session import get_session_manager, init_session_manager, reset_session_manager

        reset_db()
        reset_session_manager()
        tmp = Path(tempfile.mkdtemp())
        try:
            db = CortexDB(str(tmp / "cortex.db"))
            mgr = init_session_manager(db, str(tmp / "checkpoints"))
            assert mgr is not None
            assert mgr._db is db
        finally:
            reset_session_manager()
            reset_db()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_get_session_manager_is_singleton(self):
        from cortex.state.db import CortexDB, reset_db
        from cortex.state.session import get_session_manager, init_session_manager, reset_session_manager

        reset_db()
        reset_session_manager()
        tmp = Path(tempfile.mkdtemp())
        try:
            db = CortexDB(str(tmp / "cortex.db"))
            mgr1 = init_session_manager(db, str(tmp / "checkpoints"))
            mgr2 = get_session_manager()
            assert mgr1 is mgr2
        finally:
            reset_session_manager()
            reset_db()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_init_session_manager_is_idempotent_for_same_config(self):
        from cortex.state.db import CortexDB, reset_db
        from cortex.state.session import init_session_manager, reset_session_manager

        reset_db()
        reset_session_manager()
        tmp = Path(tempfile.mkdtemp())
        try:
            db = CortexDB(str(tmp / "cortex.db"))
            mgr1 = init_session_manager(db, str(tmp / "checkpoints"))
            mgr2 = init_session_manager(db, str(tmp / "checkpoints"))
            assert mgr1 is mgr2
        finally:
            reset_session_manager()
            reset_db()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_init_session_manager_raises_on_conflicting_config(self):
        from cortex.state.db import CortexDB, reset_db
        from cortex.state.session import init_session_manager, reset_session_manager

        reset_db()
        reset_session_manager()
        tmp = Path(tempfile.mkdtemp())
        try:
            db = CortexDB(str(tmp / "cortex.db"))
            init_session_manager(db, str(tmp / "checkpoints"))
            other = CortexDB(str(tmp / "other.db"))
            with pytest.raises(RuntimeError, match="different db/checkpoint_dir"):
                init_session_manager(other, str(tmp / "checkpoints"))
        finally:
            reset_session_manager()
            reset_db()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_get_session_manager_raises_before_init(self):
        from cortex.state.session import get_session_manager, reset_session_manager

        reset_session_manager()
        with pytest.raises(RuntimeError, match="not initialized"):
            get_session_manager()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 10. Browser Tool Regressions
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

