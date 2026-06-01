"""Tests for disabled prompt snapshot compatibility stubs."""

from cortex.prompt.snapshot import (
    build_snapshot_payload,
    include_full_tools_in_snapshot,
    is_prompt_snapshot_enabled,
    resolve_snapshot_dir,
    try_write_prompt_snapshot,
)


def test_build_snapshot_payload_redacts_prompt_and_tools():
    p = build_snapshot_payload(
        messages=[],
        tools=[{"type": "function", "function": {"name": "noop"}}],
        trajectory_id="traj1",
        cascade_id="c1",
        invocation=1,
        model="test-model",
        temperature=0.1,
        max_tokens=1024,
        include_tools_full=True,
    )
    assert p["trajectory_id"] == "traj1"
    assert p["cascade_id"] == "c1"
    assert p["invocation"] == 1
    assert p["model"] == "test-model"
    assert p["temperature"] == 0.1
    assert p["max_tokens"] == 1024
    assert p["system_messages"] == []
    assert p["tools"] is None
    assert p["tool_names"] == []


def test_resolve_snapshot_dir_checkpoint_parent():
    d = resolve_snapshot_dir("/tmp/foo/checkpoints")
    assert d.name == "prompt_snapshots"
    assert d.parent.name == "foo"


def test_include_tools_flag_respects_env(monkeypatch):
    monkeypatch.delenv("CORTEX_PROMPT_SNAPSHOT_INCLUDE_TOOLS", raising=False)
    assert include_full_tools_in_snapshot() is False
    monkeypatch.setenv("CORTEX_PROMPT_SNAPSHOT_INCLUDE_TOOLS", "0")
    assert include_full_tools_in_snapshot() is False


def test_is_enabled(monkeypatch):
    monkeypatch.delenv("CORTEX_PROMPT_SNAPSHOT", raising=False)
    assert is_prompt_snapshot_enabled() is False
    monkeypatch.setenv("CORTEX_PROMPT_SNAPSHOT", "1")
    assert is_prompt_snapshot_enabled() is False


def test_try_write_prompt_snapshot_is_noop(tmp_path):
    result = try_write_prompt_snapshot(
        checkpoint_dir=str(tmp_path / "checkpoints"),
        messages=[],
        tools=[],
        trajectory_id="traj1",
        cascade_id="c1",
        invocation=1,
        model="test-model",
        temperature=0.1,
        max_tokens=256,
    )
    assert result is None
