"""
Production-grade tests for Agent Governance (Profile injection and caching).
"""
import json
import logging

import pytest

import server
from cortex.streaming.deps import RunnerDeps


# Mock classes to avoid full FastAPI/Executor instantiation
class DummyConfig:
    def __init__(self):
        from cortex.config.settings import AgentToolSet

        self.tool_set = AgentToolSet.FULL
        self.allowed_tools = set()
        self.skills_paths = []
        self.prompt = type("PromptCfg", (), {"persona_prompt": None})()


class DummySession:
    def __init__(self, cascade_id, agent_id):
        self.cascade_id = cascade_id
        self.agent_id = agent_id


@pytest.fixture
def governance_runner(mock_profiles):
    """Partial StreamingAgentRunner with injected profile deps."""

    def _make(*, allowed_tools=None, skills=None):
        runner = server.StreamingAgentRunner.__new__(server.StreamingAgentRunner)
        runner.allowed_tools = allowed_tools
        runner.skills = skills
        runner._deps = RunnerDeps(get_agent_profile=mock_profiles)
        return runner

    return _make


@pytest.fixture
def mock_profiles():
    """Profile lookup used by RunnerDeps.get_agent_profile."""
    profiles = {
        "strict_coder": {
            "name": "Strict Coder",
            "allowed_tools": ["bash", "edit_file"],
            "skills": ["python_expert"],
            "tool_set": "command_and_edits",
        },
        "corrupt_agent": "INVALID_DATATYPE_OR_UNPARSEABLE",
    }

    def fake_get_profile(agent_id):
        if agent_id == "corrupt_agent":
            raise json.JSONDecodeError("Fake parse error", "", 0)
        return profiles.get(agent_id)

    return fake_get_profile


def test_apply_profile_config_success(governance_runner):
    from cortex.config.settings import AgentToolSet

    runner = governance_runner()
    config = DummyConfig()
    session = DummySession("c1", "strict_coder")

    runner._apply_profile_config(config, session)

    assert config.tool_set == AgentToolSet.COMMAND_AND_EDITS
    assert config.allowed_tools == {"bash", "edit_file"}
    assert config.skills_paths == ["python_expert"]
    assert hasattr(runner, "_cached_profile")
    assert runner._cached_profile["name"] == "Strict Coder"


def test_apply_profile_config_missing_profile_fallback(governance_runner, caplog):
    runner = governance_runner()
    config = DummyConfig()
    session = DummySession("c2", "non_existent_agent")

    with caplog.at_level(logging.WARNING):
        runner._apply_profile_config(config, session)

    assert config.allowed_tools == set()
    assert config.skills_paths == []
    assert "bound profile 'non_existent_agent' not found" in caplog.text


def test_apply_profile_config_corrupt_json_fallback(governance_runner, caplog):
    runner = governance_runner()
    config = DummyConfig()
    session = DummySession("c3", "corrupt_agent")

    with caplog.at_level(logging.WARNING):
        runner._apply_profile_config(config, session)

    assert config.allowed_tools == set()
    assert config.skills_paths == []
    warning_msgs = [record.message for record in caplog.records if record.levelno == logging.WARNING]
    assert any("failed to load profile 'corrupt_agent'" in msg for msg in warning_msgs)


def test_apply_profile_config_explicit_runner_overrides_agent(governance_runner):
    runner = governance_runner(allowed_tools=["readonly_tool"], skills=[])
    config = DummyConfig()
    session = DummySession("c4", "strict_coder")

    runner._apply_profile_config(config, session)

    assert config.allowed_tools == {"bash", "edit_file"}
    assert config.skills_paths == ["python_expert"]
