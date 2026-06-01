"""
Tests for cortex/trajectory.py — Trajectory steps, stats, and serialization.
"""

import time
import pytest

from cortex.state.trajectory import (
    CortexTrajectory,
    CortexTrajectoryStep,
    TrajectoryStats,
    TrajectoryType,
    TerminationReason,
)
from cortex.tools.base import StepType, StepStatus


class TestCortexTrajectoryStep:
    """Tests for individual trajectory steps."""

    def test_create_step(self):
        step = CortexTrajectoryStep(
            step_number=1,
            step_type=StepType.VIEW_FILE,
            output="file contents",
        )
        assert step.step_number == 1
        assert step.step_type == StepType.VIEW_FILE
        assert step.output == "file contents"

    def test_duration_ms(self):
        step = CortexTrajectoryStep(step_number=1, step_type=StepType.VIEW_FILE)
        step.started_at = time.time() - 1.0
        step.completed_at = time.time()
        assert step.duration_ms >= 900

    def test_mark_running(self):
        step = CortexTrajectoryStep(step_number=1, step_type=StepType.RUN_COMMAND)
        step.mark_running()
        assert step.status == StepStatus.RUNNING
        assert step.started_at > 0

    def test_mark_done(self):
        step = CortexTrajectoryStep(step_number=1, step_type=StepType.RUN_COMMAND)
        step.mark_running()
        step.mark_done("success output")
        assert step.status == StepStatus.DONE
        assert step.output == "success output"
        assert step.completed_at > 0

    def test_mark_error(self):
        step = CortexTrajectoryStep(step_number=1, step_type=StepType.RUN_COMMAND)
        step.mark_running()
        step.mark_error("something failed")
        assert step.status == StepStatus.ERROR
        assert step.error == "something failed"

    def test_to_dict(self):
        step = CortexTrajectoryStep(
            step_number=1,
            step_type=StepType.VIEW_FILE,
            output="contents",
        )
        d = step.to_dict()
        assert d["step_number"] == 1
        assert d["step_type"] == StepType.VIEW_FILE.value
        assert d["output"] == "contents"

    def test_from_dict_roundtrip(self):
        step = CortexTrajectoryStep(
            step_number=5,
            step_type=StepType.GREP_SEARCH,
            output="3 matches found",
        )
        step.mark_running()
        step.mark_done("3 matches found")
        d = step.to_dict()
        restored = CortexTrajectoryStep.from_dict(d)
        assert restored.step_number == 5
        assert restored.step_type == StepType.GREP_SEARCH
        assert restored.status == StepStatus.DONE

    def test_from_dict_unknown_step_type_maps_to_mcp_tool(self):
        """Removed tool names in old checkpoints must not break deserialization."""
        d = {
            "step_number": 1,
            "step_type": "delegate_cc",
            "status": "done",
            "source": "model",
            "arguments": {},
            "output": "",
        }
        restored = CortexTrajectoryStep.from_dict(d)
        assert restored.step_type == StepType.MCP_TOOL


class TestCortexTrajectory:
    """Tests for the trajectory container."""

    def test_create_empty(self):
        t = CortexTrajectory()
        assert len(t.steps) == 0
        assert t.type == TrajectoryType.CASCADE  # default type

    def test_add_step(self):
        t = CortexTrajectory()
        step = CortexTrajectoryStep(step_number=1, step_type=StepType.VIEW_FILE)
        t.add_step(step)
        assert len(t.steps) == 1
        assert t.steps[0] is step

    def test_create_step(self):
        t = CortexTrajectory()
        step = t.create_step(StepType.RUN_COMMAND)
        assert step.step_number == 1
        assert step.step_type == StepType.RUN_COMMAND

    def test_get_last_step(self):
        t = CortexTrajectory()
        assert t.get_last_step() is None
        s1 = t.create_step(StepType.VIEW_FILE)
        s2 = t.create_step(StepType.GREP_SEARCH)
        assert t.get_last_step() is s2

    def test_get_steps_by_type(self):
        t = CortexTrajectory()
        t.create_step(StepType.VIEW_FILE)
        t.create_step(StepType.GREP_SEARCH)
        t.create_step(StepType.VIEW_FILE)
        view_steps = t.get_steps_by_type(StepType.VIEW_FILE)
        assert len(view_steps) == 2

    def test_stats(self):
        t = CortexTrajectory()
        s = t.create_step(StepType.VIEW_FILE)
        s.mark_running()
        s.mark_done("ok")
        stats = t.stats
        assert isinstance(stats, TrajectoryStats)
        assert stats.total_steps == 1
        assert stats.to_dict()["total_steps"] == 1


class TestTrajectoryStats:
    """Tests for TrajectoryStats serialization."""

    def test_to_dict(self):
        stats = TrajectoryStats(
            total_steps=10,
            tool_calls=8,
            errors=1,
            total_duration_ms=5000.0,
        )
        d = stats.to_dict()
        assert d["total_steps"] == 10
        assert d["tool_calls"] == 8
        assert d["total_duration_ms"] == 5000.0


class TestEnums:
    """Tests for trajectory enums."""

    def test_trajectory_types(self):
        assert TrajectoryType.CASCADE.value == "cascade"
        assert TrajectoryType.DEEP_THINK.value == "deep_think"

    def test_termination_reasons(self):
        assert TerminationReason.NO_TOOL_CALL.value == "no_tool_call"
        assert TerminationReason.MAX_INVOCATIONS.value == "max_invocations"
        assert TerminationReason.USER_CANCELED.value == "user_canceled"
        assert TerminationReason.SUPERSEDED.value == "superseded"
        assert TerminationReason.ERROR.value == "error"
