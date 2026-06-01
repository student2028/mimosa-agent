"""Tests for AgentRegistry — wrapping existing agent_profiles.json."""
import json

from cortex.extensions.agent_registry import AgentRegistry


def test_list_profiles_from_file(tmp_path):
    f = tmp_path / "agents.json"
    f.write_text(json.dumps([
        {"agent_id": "a1", "name": "Coder", "tags": ["python", "backend"]},
        {"agent_id": "a2", "name": "Reviewer", "tags": ["review", "testing"]},
    ]))
    reg = AgentRegistry(profiles_file=f)
    assert reg.count == 2
    profiles = reg.list_profiles()
    assert {p["name"] for p in profiles} == {"Coder", "Reviewer"}


def test_get_and_find_by_name(tmp_path):
    f = tmp_path / "agents.json"
    f.write_text(json.dumps([
        {"agent_id": "x1", "name": "Alice", "tags": ["planning"]},
    ]))
    reg = AgentRegistry(profiles_file=f)
    assert reg.get("x1")["name"] == "Alice"
    assert reg.find_by_name("alice")["agent_id"] == "x1"
    assert reg.find_by_name("Ghost") is None


def test_find_by_tag(tmp_path):
    f = tmp_path / "agents.json"
    f.write_text(json.dumps([
        {"agent_id": "a1", "name": "Coder", "tags": ["python"]},
        {"agent_id": "a2", "name": "DBA", "tags": ["database"]},
    ]))
    reg = AgentRegistry(profiles_file=f)
    results = reg.find_by_tag("python")
    assert len(results) == 1
    assert results[0]["name"] == "Coder"


def test_match_work_item_tags(tmp_path):
    f = tmp_path / "agents.json"
    f.write_text(json.dumps([
        {"agent_id": "a1", "name": "Coder", "tags": ["python", "backend"]},
        {"agent_id": "a2", "name": "DBA", "tags": ["database", "sql", "migration"]},
    ]))
    reg = AgentRegistry(profiles_file=f)
    best = reg.match_work_item_tags(["database", "migration"])
    assert best is not None
    assert best["name"] == "DBA"


def test_match_returns_none_when_no_overlap(tmp_path):
    f = tmp_path / "agents.json"
    f.write_text(json.dumps([
        {"agent_id": "a1", "name": "Coder", "tags": ["python"]},
    ]))
    reg = AgentRegistry(profiles_file=f)
    assert reg.match_work_item_tags(["graphics", "shader"]) is None
    assert reg.match_work_item_tags([]) is None


def test_empty_registry():
    reg = AgentRegistry()  # no file
    assert reg.count == 0
    assert reg.list_profiles() == []
    assert reg.first_available() is None


def test_first_available(tmp_path):
    f = tmp_path / "agents.json"
    f.write_text(json.dumps([
        {"agent_id": "a1", "name": "First"},
        {"agent_id": "a2", "name": "Second"},
    ]))
    reg = AgentRegistry(profiles_file=f)
    first = reg.first_available()
    assert first is not None
    assert first["name"] == "First"
