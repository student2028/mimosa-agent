"""Tests for Phase 5.3 swarm tools (team_create, send_message, await_message)."""

from __future__ import annotations

import pytest

from cortex.tools.base import ExecutionContext
from cortex.tools.registry import ToolRegistry
from cortex.tools.swarm import (
    AwaitMessageTool,
    SendMessageTool,
    TeamCreateTool,
    disband_team,
    reset_teams_for_tests,
)
from cortex.engine import register_default_tools


@pytest.fixture(autouse=True)
def _clean_swarm_registry():
    reset_teams_for_tests()
    yield
    reset_teams_for_tests()


def test_swarm_tools_registered():
    reg = ToolRegistry()
    register_default_tools(reg)
    for name in ("team_create", "send_message", "await_message"):
        assert reg.has_tool(name)


def test_team_create_requires_conversation_id():
    tool = TeamCreateTool()
    ctx = ExecutionContext(metadata={})
    r = tool.execute({"TeamName": "t1", "Roles": ["a"]}, ctx)
    assert not r.success
    assert "conversation_id" in (r.error or r.output).lower()


def test_team_create_rejected_inside_worker():
    tool = TeamCreateTool()
    ctx = ExecutionContext(metadata={"conversation_id": "c1", "swarm_worker_role": "frontend_dev"})
    r = tool.execute({"TeamName": "t1", "Roles": ["a"]}, ctx)
    assert not r.success
    assert "coordinator" in (r.error or r.output).lower()


def test_send_message_unknown_team():
    tool = SendMessageTool()
    ctx = ExecutionContext(metadata={"conversation_id": "c1"})
    r = tool.execute(
        {"TeamName": "nope", "Target": "a", "Content": "hello"},
        ctx,
    )
    assert not r.success


def test_team_create_then_duplicate():
    create = TeamCreateTool()
    ctx = ExecutionContext(metadata={"conversation_id": "dup-conv"})
    assert create.execute({"TeamName": "dup", "Roles": ["x"]}, ctx).success
    r2 = create.execute({"TeamName": "dup", "Roles": ["y"]}, ctx)
    assert not r2.success
    assert "already exists" in (r2.error or r2.output).lower()
    disband_team("dup-conv", "dup")


def test_coordinator_mode_prompt_append():
    from cortex.config import CascadeConfig

    c = CascadeConfig()
    c.coordinator_mode = True
    p = c.get_effective_system_prompt()
    assert isinstance(p, str)
    assert "You are a Coordinator" in p
    assert "team_create" in p
