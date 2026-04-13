"""Tests for WeChat login state directory resolution."""

from pathlib import Path


def test_state_dir_prefers_mimosa_env(monkeypatch):
    from routes.wechat_login import _state_dir

    monkeypatch.setenv("MIMOSA_STATE_DIR", "/tmp/mimosa-state")
    monkeypatch.setenv("OPENCLAW_STATE_DIR", "/tmp/legacy-openclaw")
    monkeypatch.setenv("CLAWDBOT_STATE_DIR", "/tmp/legacy-clawdbot")

    assert _state_dir() == Path("/tmp/mimosa-state")


def test_state_dir_falls_back_to_legacy_env(monkeypatch):
    from routes.wechat_login import _state_dir

    monkeypatch.delenv("MIMOSA_STATE_DIR", raising=False)
    monkeypatch.setenv("OPENCLAW_STATE_DIR", "/tmp/legacy-openclaw")
    monkeypatch.setenv("CLAWDBOT_STATE_DIR", "/tmp/legacy-clawdbot")

    assert _state_dir() == Path("/tmp/legacy-openclaw")


def test_state_dir_defaults_to_hidden_mimosa_dir(monkeypatch, tmp_path):
    from routes.wechat_login import _state_dir

    monkeypatch.delenv("MIMOSA_STATE_DIR", raising=False)
    monkeypatch.delenv("OPENCLAW_STATE_DIR", raising=False)
    monkeypatch.delenv("CLAWDBOT_STATE_DIR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    assert _state_dir() == tmp_path / ".mimosa"
