"""
Production-grade tests for Agent Governance (Profile injection and caching).
"""
import json
import logging
from unittest.mock import MagicMock

import pytest

import server

# Mock classes to avoid full FastAPI/Executor instantiation
class DummyConfig:
    def __init__(self):
        self.allowed_tools = set()
        self.skills_paths = []

class DummySession:
    def __init__(self, cascade_id, agent_id):
        self.cascade_id = cascade_id
        self.agent_id = agent_id


@pytest.fixture
def mock_profiles(monkeypatch):
    """Mock the _get_agent_profile utility in server.py"""
    profiles = {
        "strict_coder": {
            "name": "Strict Coder",
            "allowed_tools": ["bash", "edit_file"],
            "skills": ["python_expert"]
        },
        "corrupt_agent": "INVALID_DATATYPE_OR_UNPARSEABLE"
    }
    
    def fake_get_profile(agent_id):
        if agent_id == "corrupt_agent":
            raise json.JSONDecodeError("Fake parse error", "", 0)
        return profiles.get(agent_id)
        
    monkeypatch.setattr(server, "_get_agent_profile", fake_get_profile)


def test_apply_profile_config_success(mock_profiles):
    # Setup partial runner instance
    runner = server.StreamingAgentRunner.__new__(server.StreamingAgentRunner)
    runner.allowed_tools = None
    runner.skills = None
    
    config = DummyConfig()
    session = DummySession("c1", "strict_coder")
    
    runner._apply_profile_config(config, session)
    
    assert config.allowed_tools == {"bash", "edit_file"}
    assert config.skills_paths == ["python_expert"]
    # Profile should be cached on runner
    assert hasattr(runner, "_cached_profile")
    assert runner._cached_profile["name"] == "Strict Coder"


def test_apply_profile_config_missing_profile_fallback(mock_profiles, caplog):
    runner = server.StreamingAgentRunner.__new__(server.StreamingAgentRunner)
    runner.allowed_tools = None
    runner.skills = None
    
    config = DummyConfig()
    session = DummySession("c2", "non_existent_agent")
    
    with caplog.at_level(logging.WARNING):
        runner._apply_profile_config(config, session)
        
    # Should fallback to unrestricted (empty set/list means all allowed in Executor logic)
    assert config.allowed_tools == set()
    assert config.skills_paths == []
    
    assert "bound profile 'non_existent_agent' not found" in caplog.text


def test_apply_profile_config_corrupt_json_fallback(mock_profiles, caplog):
    runner = server.StreamingAgentRunner.__new__(server.StreamingAgentRunner)
    runner.allowed_tools = None
    runner.skills = None
    
    config = DummyConfig()
    session = DummySession("c3", "corrupt_agent")
    
    with caplog.at_level(logging.WARNING):
        runner._apply_profile_config(config, session)
        
    # Should catch JSONDecodeError, log warning, and fallback gracefully
    assert config.allowed_tools == set()
    assert config.skills_paths == []
    
    warning_msgs = [record.message for record in caplog.records if record.levelno == logging.WARNING]
    assert any("failed to load profile 'corrupt_agent'" in msg for msg in warning_msgs)


def test_apply_profile_config_explicit_runner_overrides_agent(mock_profiles):
    # Server logic was updated: Profile takes precedence; runner params are fallback
    runner = server.StreamingAgentRunner.__new__(server.StreamingAgentRunner)
    runner.allowed_tools = ["readonly_tool"]
    runner.skills = []
    
    config = DummyConfig()
    session = DummySession("c4", "strict_coder")  # strict_coder has bash, edit_file
    
    runner._apply_profile_config(config, session)
    
    # Profile values win
    assert config.allowed_tools == {"bash", "edit_file"}
    assert config.skills_paths == ["python_expert"]
