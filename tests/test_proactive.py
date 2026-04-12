"""
Industrial-grade tests for the Proactive Capabilities module.

Covers:
  - NotificationManager: parallel dispatch, history, channel lifecycle
  - DesktopChannel: returncode checking, AppleScript sanitization
  - WebhookChannel: SSRF guard, urllib POST, disabled state
  - FeishuChannel: thread-safe atomic writes, pruning, corruption recovery
  - CreateSkillTool: YAML safety, overwrite protection, name sanitization
  - NotifyUserTool: manager delegation, osascript fallback
  - Webhook endpoint: auth (hmac), Content-Length guard, payload handling
  - Notify config endpoint: SSRF guard, persistence
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Fixtures
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@pytest.fixture
def tmp_dir():
    d = tempfile.mkdtemp(prefix="cortex_test_")
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def notification_manager():
    from cortex.notify import NotificationManager
    return NotificationManager()


@pytest.fixture
def feishu_channel(tmp_dir):
    from cortex.notify import FeishuChannel
    return FeishuChannel(queue_file=tmp_dir / "feishu_queue.json")


@pytest.fixture
def skill_ctx(tmp_dir):
    from cortex.tools.base import ExecutionContext
    return ExecutionContext(workspace_paths=[str(tmp_dir)])


@pytest.fixture
def skill_tool():
    from cortex.tools.extra_tools import CreateSkillTool
    return CreateSkillTool()


@pytest.fixture
def notify_tool():
    from cortex.tools.extra_tools import NotifyUserTool
    return NotifyUserTool()


@pytest.fixture(autouse=True)
def cleanup_test_skills():
    """Remove any test skills created during tests."""
    yield
    base = Path.home() / ".agents" / "skills"
    for name in ("test-skill", "yaml-edge", "overwrite-me", "sanitize-test",
                 "my--skill", "my-skill", "a", "---"):
        p = base / name
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 1. Notification dataclass
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestNotification:
    def test_to_dict_has_all_fields(self):
        from cortex.notify import Notification
        n = Notification(title="hello", body="world", source="test")
        d = n.to_dict()
        assert set(d.keys()) == {"id", "title", "body", "source", "priority", "created_at", "metadata"}
        assert d["title"] == "hello"
        assert d["source"] == "test"
        assert d["priority"] == "normal"

    def test_auto_id_unique(self):
        from cortex.notify import Notification
        ids = {Notification().id for _ in range(100)}
        assert len(ids) == 100, "IDs should be unique"

    def test_created_at_is_recent(self):
        from cortex.notify import Notification
        n = Notification()
        assert abs(n.created_at - time.time()) < 2


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 2. AppleScript sanitization
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestAppleScriptSanitization:
    def test_escapes_backslash(self):
        from cortex.notify import _sanitize_applescript_string
        assert _sanitize_applescript_string("a\\b") == "a\\\\b"

    def test_escapes_double_quote(self):
        from cortex.notify import _sanitize_applescript_string
        assert _sanitize_applescript_string('say "hi"') == 'say \\"hi\\"'

    def test_strips_control_chars(self):
        from cortex.notify import _sanitize_applescript_string
        # \x01 is a control character that should be removed
        result = _sanitize_applescript_string("hello\x01world")
        assert "\x01" not in result
        assert "helloworld" in result

    def test_preserves_newlines_and_tabs(self):
        from cortex.notify import _sanitize_applescript_string
        result = _sanitize_applescript_string("line1\nline2\ttab")
        assert "\n" in result
        assert "\t" in result

    def test_empty_string(self):
        from cortex.notify import _sanitize_applescript_string
        assert _sanitize_applescript_string("") == ""

    def test_unicode_preserved(self):
        from cortex.notify import _sanitize_applescript_string
        result = _sanitize_applescript_string("你好🤖世界")
        assert "你好" in result
        assert "🤖" in result


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 3. DesktopChannel
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestDesktopChannel:
    def test_name(self):
        from cortex.notify import DesktopChannel
        assert DesktopChannel().name() == "desktop"

    def test_is_enabled_always_true(self):
        from cortex.notify import DesktopChannel
        assert DesktopChannel().is_enabled() is True

    def test_send_checks_returncode(self):
        from cortex.notify import DesktopChannel, Notification
        ch = DesktopChannel()
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stderr=b"error msg")
            result = ch.send(Notification(title="test", body="body"))
            assert result is False

    def test_send_success_on_zero_returncode(self):
        from cortex.notify import DesktopChannel, Notification
        ch = DesktopChannel()
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            result = ch.send(Notification(title="test", body="body"))
            assert result is True

    def test_send_truncates_long_title(self):
        from cortex.notify import DesktopChannel, Notification
        ch = DesktopChannel()
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            long_title = "A" * 500
            ch.send(Notification(title=long_title, body="x"))
            # The osascript call should have truncated title to 100 chars
            script_arg = mock_run.call_args[0][0][2]  # ["osascript", "-e", script]
            # Title appears as subtitle in the script
            assert "A" * 101 not in script_arg

    def test_send_handles_timeout(self):
        from cortex.notify import DesktopChannel, Notification
        import subprocess
        ch = DesktopChannel()
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("osascript", 5)):
            result = ch.send(Notification(title="test", body="body"))
            assert result is False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 4. WebhookChannel
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestWebhookChannel:
    def test_name(self):
        from cortex.notify import WebhookChannel
        assert WebhookChannel().name() == "webhook"

    def test_disabled_when_no_url(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel()
        assert ch.is_enabled() is False
        assert ch.send(MagicMock()) is False

    def test_enabled_when_url_set(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="https://hooks.example.com/test")
        assert ch.is_enabled() is True

    # ── SSRF Guard ──

    def test_ssrf_blocks_localhost(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="http://localhost:8080/steal")
        assert ch._is_safe_url(ch._url) is False

    def test_ssrf_blocks_127(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="http://127.0.0.1/admin")
        assert ch._is_safe_url(ch._url) is False

    def test_ssrf_blocks_metadata_ip(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="http://169.254.169.254/latest/meta-data/")
        assert ch._is_safe_url(ch._url) is False

    def test_ssrf_blocks_non_http(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="ftp://evil.com/payload")
        assert ch._is_safe_url(ch._url) is False

    def test_ssrf_allows_valid_https(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="https://hooks.slack.com/services/xxx")
        assert ch._is_safe_url(ch._url) is True

    def test_ssrf_case_insensitive(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="HTTP://LOCALHOST:9999")
        assert ch._is_safe_url(ch._url) is False

    def test_send_blocked_by_ssrf(self):
        from cortex.notify import WebhookChannel, Notification
        ch = WebhookChannel(url="http://127.0.0.1:8080/admin")
        result = ch.send(Notification(title="test", body="body"))
        assert result is False

    def test_send_uses_urllib(self):
        from cortex.notify import WebhookChannel, Notification
        ch = WebhookChannel(url="https://hooks.example.com/test")
        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_response = MagicMock()
            mock_response.status = 200
            mock_response.__enter__ = MagicMock(return_value=mock_response)
            mock_response.__exit__ = MagicMock(return_value=False)
            mock_urlopen.return_value = mock_response
            result = ch.send(Notification(title="t", body="b"))
            assert result is True
            mock_urlopen.assert_called_once()

    def test_send_custom_headers(self):
        from cortex.notify import WebhookChannel, Notification
        ch = WebhookChannel(
            url="https://hooks.example.com/test",
            headers={"Authorization": "Bearer tok123"},
        )
        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_response = MagicMock()
            mock_response.status = 200
            mock_response.__enter__ = MagicMock(return_value=mock_response)
            mock_response.__exit__ = MagicMock(return_value=False)
            mock_urlopen.return_value = mock_response
            ch.send(Notification(title="t", body="b"))
            req = mock_urlopen.call_args[0][0]
            assert req.get_header("Authorization") == "Bearer tok123"

    def test_send_returns_false_on_4xx(self):
        from cortex.notify import WebhookChannel, Notification
        ch = WebhookChannel(url="https://hooks.example.com/test")
        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_response = MagicMock()
            mock_response.status = 403
            mock_response.__enter__ = MagicMock(return_value=mock_response)
            mock_response.__exit__ = MagicMock(return_value=False)
            mock_urlopen.return_value = mock_response
            result = ch.send(Notification(title="t", body="b"))
            assert result is False

    def test_send_handles_network_error(self):
        from cortex.notify import WebhookChannel, Notification
        import urllib.error
        ch = WebhookChannel(url="https://hooks.example.com/test")
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timeout")):
            result = ch.send(Notification(title="t", body="b"))
            assert result is False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 5. FeishuChannel
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestFeishuChannel:
    def test_name(self):
        from cortex.notify import FeishuChannel
        assert FeishuChannel().name() == "feishu"

    def test_disabled_when_no_file(self):
        from cortex.notify import FeishuChannel
        ch = FeishuChannel()
        assert ch.is_enabled() is False
        assert ch.send(MagicMock()) is False

    def test_enabled_when_file_set(self, feishu_channel):
        assert feishu_channel.is_enabled() is True

    def test_creates_queue_file(self, feishu_channel, tmp_dir):
        from cortex.notify import Notification
        feishu_channel.send(Notification(title="hello", body="world"))
        qf = tmp_dir / "feishu_queue.json"
        assert qf.exists()
        data = json.loads(qf.read_text())
        assert len(data) == 1
        assert data[0]["title"] == "hello"
        assert data[0]["content"] == "world"

    def test_appends_to_existing_queue(self, feishu_channel, tmp_dir):
        from cortex.notify import Notification
        feishu_channel.send(Notification(title="a", body="1"))
        feishu_channel.send(Notification(title="b", body="2"))
        data = json.loads((tmp_dir / "feishu_queue.json").read_text())
        assert len(data) == 2
        assert data[0]["title"] == "a"
        assert data[1]["title"] == "b"

    def test_recovers_from_corrupted_file(self, feishu_channel, tmp_dir):
        from cortex.notify import Notification
        qf = tmp_dir / "feishu_queue.json"
        qf.write_text("NOT VALID JSON!!!", encoding="utf-8")
        result = feishu_channel.send(Notification(title="recovery", body="ok"))
        assert result is True
        data = json.loads(qf.read_text())
        assert len(data) == 1
        assert data[0]["title"] == "recovery"

    def test_pruning_at_max_queue_size(self, feishu_channel, tmp_dir):
        from cortex.notify import Notification
        qf = tmp_dir / "feishu_queue.json"
        # Seed with 500 entries
        seed = [{"id": f"old{i}", "title": f"old{i}", "content": "x", "created_at": 0}
                for i in range(500)]
        qf.write_text(json.dumps(seed), encoding="utf-8")
        # Add one more
        feishu_channel.send(Notification(title="new", body="y"))
        data = json.loads(qf.read_text())
        assert len(data) == 500  # 499 kept + 1 new = 500
        assert data[-1]["title"] == "new"
        assert data[0]["title"] != "old0"  # oldest pruned

    def test_thread_safety(self, feishu_channel, tmp_dir):
        """Concurrent sends should not corrupt the queue file."""
        from cortex.notify import Notification
        errors = []

        def send_many(prefix, count):
            for i in range(count):
                try:
                    feishu_channel.send(Notification(title=f"{prefix}-{i}", body="x"))
                except Exception as e:
                    errors.append(e)

        threads = [
            threading.Thread(target=send_many, args=(f"t{t}", 20))
            for t in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"Thread errors: {errors}"
        data = json.loads((tmp_dir / "feishu_queue.json").read_text())
        assert len(data) == 100  # 5 threads × 20 sends
        # All IDs should be unique
        ids = [item["id"] for item in data]
        assert len(set(ids)) == 100

    def test_created_at_is_milliseconds(self, feishu_channel, tmp_dir):
        from cortex.notify import Notification
        feishu_channel.send(Notification(title="ts", body="x"))
        data = json.loads((tmp_dir / "feishu_queue.json").read_text())
        ts = data[0]["created_at"]
        # Should be in milliseconds (13+ digits), not seconds (10 digits)
        assert ts > 1_000_000_000_000, f"Timestamp looks like seconds, not ms: {ts}"


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 6. NotificationManager
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestNotificationManager:
    def test_register_channel(self, notification_manager):
        from cortex.notify import DesktopChannel
        notification_manager.register(DesktopChannel())
        channels = notification_manager.list_channels()
        assert any(ch["name"] == "desktop" for ch in channels)

    def test_register_replaces_same_name(self, notification_manager):
        from cortex.notify import WebhookChannel
        notification_manager.register(WebhookChannel(url="https://a.com"))
        notification_manager.register(WebhookChannel(url="https://b.com"))
        channels = notification_manager.list_channels()
        webhook_count = sum(1 for ch in channels if ch["name"] == "webhook")
        assert webhook_count == 1

    def test_notify_returns_notification(self, notification_manager):
        from cortex.notify import Notification
        n = notification_manager.notify(title="hello", body="world")
        assert isinstance(n, Notification)
        assert n.title == "hello"

    def test_notify_records_history(self, notification_manager):
        notification_manager.notify(title="h1", body="b1")
        notification_manager.notify(title="h2", body="b2")
        history = notification_manager.get_history()
        assert len(history) == 2
        # Most recent first
        assert history[0]["title"] == "h2"
        assert history[1]["title"] == "h1"

    def test_history_respects_limit(self, notification_manager):
        for i in range(10):
            notification_manager.notify(title=f"n{i}", body="x")
        history = notification_manager.get_history(limit=3)
        assert len(history) == 3

    def test_history_pruned_at_max(self, notification_manager):
        for i in range(550):
            notification_manager.notify(title=f"n{i}", body="x")
        # Internal history should be capped at 500
        assert len(notification_manager._history) <= 500

    def test_parallel_dispatch(self, notification_manager):
        """Channels should be dispatched in parallel, not serial."""
        from cortex.notify import NotificationChannel, Notification

        call_times = {}

        class SlowChannel(NotificationChannel):
            def __init__(self, name_str: str, delay: float):
                self._name = name_str
                self._delay = delay

            def name(self):
                return self._name

            def send(self, notification):
                t0 = time.time()
                time.sleep(self._delay)
                call_times[self._name] = (t0, time.time())
                return True

        notification_manager.register(SlowChannel("slow_a", 0.3))
        notification_manager.register(SlowChannel("slow_b", 0.3))

        t0 = time.time()
        notification_manager.notify(title="parallel", body="test")
        elapsed = time.time() - t0

        # If serial: ~0.6s. If parallel: ~0.3s.
        assert elapsed < 0.5, f"Dispatch took {elapsed:.2f}s — not parallel!"

    def test_channel_filter(self, notification_manager):
        from cortex.notify import NotificationChannel, Notification

        class FakeChannel(NotificationChannel):
            def __init__(self, n):
                self._name = n
                self.sent = False

            def name(self):
                return self._name

            def send(self, notification):
                self.sent = True
                return True

        ch_a = FakeChannel("alpha")
        ch_b = FakeChannel("beta")
        notification_manager.register(ch_a)
        notification_manager.register(ch_b)

        notification_manager.notify(title="filtered", body="x", channels=["alpha"])

        history = notification_manager.get_history(limit=1)
        delivery = history[0]["delivery"]
        assert delivery["alpha"] is True
        assert delivery["beta"] is False

    def test_channel_exception_doesnt_crash(self, notification_manager):
        from cortex.notify import NotificationChannel

        class BrokenChannel(NotificationChannel):
            def name(self):
                return "broken"

            def send(self, notification):
                raise RuntimeError("boom!")

        notification_manager.register(BrokenChannel())
        # Should not raise
        n = notification_manager.notify(title="survive", body="x")
        assert n.title == "survive"
        history = notification_manager.get_history(limit=1)
        assert history[0]["delivery"]["broken"] is False

    def test_has_reusable_executor(self, notification_manager):
        """Executor should be instance-level, not created per call."""
        assert hasattr(notification_manager, "_executor")
        executor = notification_manager._executor
        notification_manager.notify(title="a", body="b")
        assert notification_manager._executor is executor  # same instance


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 7. CreateSkillTool
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestCreateSkillTool:
    def test_creates_skill_file(self, skill_tool, skill_ctx):
        r = skill_tool.execute(
            {"Name": "test-skill", "Description": "A test skill", "Instructions": "# Run test"},
            skill_ctx,
        )
        assert r.success
        p = Path.home() / ".agents" / "skills" / "test-skill" / "SKILL.md"
        assert p.exists()
        content = p.read_text()
        assert "---" in content
        assert "test-skill" in content
        assert "# Run test" in content

    def test_yaml_safety_with_special_chars(self, skill_tool, skill_ctx):
        import yaml
        desc = 'Has: colons, "quotes", #hashes, and back\\slashes'
        r = skill_tool.execute(
            {"Name": "yaml-edge", "Description": desc, "Instructions": "step 1"},
            skill_ctx,
        )
        assert r.success
        p = Path.home() / ".agents" / "skills" / "yaml-edge" / "SKILL.md"
        content = p.read_text()
        # Parse the YAML frontmatter
        parts = content.split("---")
        assert len(parts) >= 3  # ---, yaml, ---, content
        parsed = yaml.safe_load(parts[1])
        assert parsed["description"] == desc  # roundtrip must be exact

    def test_yaml_multiline_description(self, skill_tool, skill_ctx):
        import yaml
        desc = "Line one\nLine two\nLine three"
        r = skill_tool.execute(
            {"Name": "test-skill", "Description": desc, "Instructions": "x"},
            skill_ctx,
        )
        assert r.success
        p = Path.home() / ".agents" / "skills" / "test-skill" / "SKILL.md"
        parsed = yaml.safe_load(p.read_text().split("---")[1])
        assert parsed["description"] == desc

    def test_overwrite_protection(self, skill_tool, skill_ctx):
        skill_tool.execute(
            {"Name": "overwrite-me", "Description": "v1", "Instructions": "old"},
            skill_ctx,
        )
        r2 = skill_tool.execute(
            {"Name": "overwrite-me", "Description": "v2", "Instructions": "new"},
            skill_ctx,
        )
        assert not r2.success
        assert "already exists" in r2.output

    def test_overwrite_with_flag(self, skill_tool, skill_ctx):
        skill_tool.execute(
            {"Name": "overwrite-me", "Description": "v1", "Instructions": "old"},
            skill_ctx,
        )
        r2 = skill_tool.execute(
            {"Name": "overwrite-me", "Description": "v2", "Instructions": "new", "Overwrite": True},
            skill_ctx,
        )
        assert r2.success
        content = (Path.home() / ".agents" / "skills" / "overwrite-me" / "SKILL.md").read_text()
        assert "new" in content

    def test_name_sanitization(self, skill_tool, skill_ctx):
        r = skill_tool.execute(
            {"Name": "My Skill!@#$", "Description": "d", "Instructions": "i"},
            skill_ctx,
        )
        assert r.success
        assert "my-skill" in r.output.lower() or "my-skill" in str(r.metadata.get("skill_name", ""))

    def test_empty_name_rejected(self, skill_tool, skill_ctx):
        r = skill_tool.execute(
            {"Name": "", "Description": "d", "Instructions": "i"},
            skill_ctx,
        )
        assert not r.success

    def test_empty_description_rejected(self, skill_tool, skill_ctx):
        r = skill_tool.execute(
            {"Name": "test-skill", "Description": "", "Instructions": "i"},
            skill_ctx,
        )
        assert not r.success

    def test_empty_instructions_rejected(self, skill_tool, skill_ctx):
        r = skill_tool.execute(
            {"Name": "test-skill", "Description": "d", "Instructions": ""},
            skill_ctx,
        )
        assert not r.success

    def test_path_traversal_blocked(self, skill_tool, skill_ctx):
        # The regex replaces / with -, and .. check catches ..
        r = skill_tool.execute(
            {"Name": "../../etc/passwd", "Description": "d", "Instructions": "i"},
            skill_ctx,
        )
        # Should either fail or sanitize the name (no actual path traversal)
        if r.success:
            assert ".." not in str(r.metadata.get("path", ""))

    def test_scripts_written(self, skill_tool, skill_ctx):
        r = skill_tool.execute(
            {
                "Name": "test-skill",
                "Description": "d",
                "Instructions": "i",
                "Scripts": {"run.sh": "#!/bin/bash\necho hi", "helper.py": "print('x')"},
            },
            skill_ctx,
        )
        assert r.success
        scripts_dir = Path.home() / ".agents" / "skills" / "test-skill" / "scripts"
        assert (scripts_dir / "run.sh").exists()
        assert (scripts_dir / "helper.py").exists()
        # Shell script should be executable
        assert os.access(scripts_dir / "run.sh", os.X_OK)

    def test_tool_parameters_schema(self, skill_tool):
        params = skill_tool.tool_parameters()
        props = params["properties"]
        assert "Name" in props
        assert "Description" in props
        assert "Instructions" in props
        assert "Overwrite" in props
        assert "Scripts" in props
        assert params["required"] == ["Name", "Description", "Instructions"]


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 8. NotifyUserTool
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestNotifyUserTool:
    def test_delegates_to_notification_manager(self, notify_tool):
        from cortex.tools.base import ExecutionContext
        from cortex.notify import NotificationManager

        mgr = NotificationManager()
        ctx = ExecutionContext(workspace_paths=["/tmp"])
        ctx.metadata["notification_manager"] = mgr

        r = notify_tool.execute({"Title": "Alert", "Body": "Something happened"}, ctx)
        assert r.success
        assert "Alert" in r.output

        # Check that it was recorded in the manager's history
        history = mgr.get_history()
        assert len(history) == 1
        assert history[0]["title"] == "Alert"

    def test_rejects_empty_title(self, notify_tool, skill_ctx):
        r = notify_tool.execute({"Title": "", "Body": "x"}, skill_ctx)
        assert not r.success

    def test_rejects_empty_body(self, notify_tool, skill_ctx):
        r = notify_tool.execute({"Title": "x", "Body": ""}, skill_ctx)
        assert not r.success

    def test_fallback_osascript_when_no_manager(self, notify_tool, skill_ctx):
        # No notification_manager in context → fallback to osascript
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            r = notify_tool.execute({"Title": "Fallback", "Body": "test"}, skill_ctx)
            assert r.success
            assert "fallback" in r.output.lower() or "osascript" in r.output.lower()

    def test_channels_parameter_passed(self, notify_tool):
        from cortex.tools.base import ExecutionContext
        from cortex.notify import NotificationManager, NotificationChannel

        class TrackingChannel(NotificationChannel):
            def __init__(self, n):
                self._name = n
                self.was_called = False

            def name(self):
                return self._name

            def send(self, notification):
                self.was_called = True
                return True

        mgr = NotificationManager()
        ch_desk = TrackingChannel("desktop")
        ch_feishu = TrackingChannel("feishu")
        mgr.register(ch_desk)
        mgr.register(ch_feishu)

        ctx = ExecutionContext(workspace_paths=["/tmp"])
        ctx.metadata["notification_manager"] = mgr

        notify_tool.execute(
            {"Title": "Selective", "Body": "x", "Channels": ["desktop"]}, ctx
        )
        # Only desktop should have been dispatched
        history = mgr.get_history(limit=1)
        assert history[0]["delivery"]["desktop"] is True
        assert history[0]["delivery"]["feishu"] is False


class TestNotifyWeChatTool:
    def test_routes_only_to_wechat(self, tmp_dir):
        from cortex.notify import NotificationManager, WeChatChannel
        from cortex.tools.base import ExecutionContext
        from cortex.tools.extra_tools import NotifyWeChatTool

        queue_file = tmp_dir / "wechat_queue.json"
        mgr = NotificationManager()
        mgr.register(WeChatChannel(queue_file=queue_file))

        ctx = ExecutionContext(workspace_paths=["/tmp"])
        ctx.metadata["notification_manager"] = mgr

        tool = NotifyWeChatTool()
        result = tool.execute({"Title": "微信提醒", "Body": "请看这条消息"}, ctx)

        assert result.success
        assert "微信通知已发送" in result.output

        history = mgr.get_history(limit=1)
        assert history[0]["delivery"]["wechat"] is True
        payload = json.loads(queue_file.read_text("utf-8"))
        assert payload[-1]["title"] == "微信提醒"

    def test_rejects_missing_notification_manager(self):
        from cortex.tools.base import ExecutionContext
        from cortex.tools.extra_tools import NotifyWeChatTool

        tool = NotifyWeChatTool()
        ctx = ExecutionContext(workspace_paths=["/tmp"])
        result = tool.execute({"Title": "微信提醒", "Body": "请看这条消息"}, ctx)

        assert not result.success
        assert "notification manager" in (result.error or "").lower()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 9. Webhook endpoint (server.py)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestWebhookEndpoint:
    """Tests for POST /v1/webhook using FastAPI TestClient."""

    @pytest.fixture
    def client(self):
        from tests.helpers import AuthedTestClient
        import server
        return AuthedTestClient(server.app, server.AUTH_TOKEN)

    def test_accepts_valid_event(self, client):
        resp = client.post("/v1/webhook", json={
            "event_type": "test_event",
            "source": "pytest",
            "payload": {"key": "value"},
        })
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["event_type"] == "test_event"
        assert "cascade_id" in data

    def test_rejects_invalid_json(self, client):
        resp = client.post(
            "/v1/webhook",
            content=b"NOT JSON",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 400

    def test_content_length_guard(self, client):
        resp = client.post(
            "/v1/webhook",
            content=b'{"event_type":"x"}',
            headers={
                "Content-Type": "application/json",
                "Content-Length": "999999999",  # ~1GB, exceeds 5MB
            },
        )
        assert resp.status_code == 413

    def test_content_length_malformed_no_crash(self, client):
        resp = client.post(
            "/v1/webhook",
            content=b'{"event_type":"x"}',
            headers={
                "Content-Type": "application/json",
                "Content-Length": "not-a-number",
            },
        )
        # Should not 500 — either 200 (if body parses) or graceful error
        assert resp.status_code != 500

    def test_auth_required_when_secret_set(self, client):
        with patch.dict(os.environ, {"WEBHOOK_SECRET": "my-secret-token"}):
            resp = client.post("/v1/webhook", json={"event_type": "test"})
            assert resp.status_code == 401

    def test_auth_accepts_correct_token(self, client):
        with patch.dict(os.environ, {"WEBHOOK_SECRET": "my-secret-token"}):
            resp = client.post(
                "/v1/webhook",
                json={"event_type": "test"},
                headers={"X-Webhook-Token": "my-secret-token"},
            )
            assert resp.status_code == 200

    def test_auth_rejects_wrong_token(self, client):
        with patch.dict(os.environ, {"WEBHOOK_SECRET": "my-secret-token"}):
            resp = client.post(
                "/v1/webhook",
                json={"event_type": "test"},
                headers={"X-Webhook-Token": "wrong-token"},
            )
            assert resp.status_code == 401

    def test_auth_via_query_param(self, client):
        with patch.dict(os.environ, {"WEBHOOK_SECRET": "qs-secret"}):
            resp = client.post(
                "/v1/webhook?secret=qs-secret",
                json={"event_type": "test"},
            )
            assert resp.status_code == 200

    def test_no_auth_when_secret_not_set(self, client):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WEBHOOK_SECRET", None)
            resp = client.post("/v1/webhook", json={"event_type": "open"})
            assert resp.status_code == 200


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 10. Notify config endpoint
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestNotifyConfigEndpoint:
    @pytest.fixture
    def client(self):
        from tests.helpers import AuthedTestClient
        import server
        return AuthedTestClient(server.app, server.AUTH_TOKEN)

    def test_ssrf_blocks_localhost(self, client):
        resp = client.post("/v1/notify/config", json={
            "webhook_url": "http://localhost:9999/steal",
        })
        assert resp.status_code == 400
        assert "Unsafe" in resp.json().get("error", "")

    def test_ssrf_blocks_127(self, client):
        resp = client.post("/v1/notify/config", json={
            "webhook_url": "http://127.0.0.1:8080/admin",
        })
        assert resp.status_code == 400

    def test_ssrf_blocks_metadata_ip(self, client):
        resp = client.post("/v1/notify/config", json={
            "webhook_url": "http://169.254.169.254/latest/meta-data/",
        })
        assert resp.status_code == 400

    def test_accepts_valid_url(self, client):
        resp = client.post("/v1/notify/config", json={
            "webhook_url": "https://hooks.slack.com/test",
        })
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True

    def test_channels_listed(self, client):
        resp = client.get("/v1/notify/channels")
        assert resp.status_code == 200
        names = [ch["name"] for ch in resp.json()["channels"]]
        assert "desktop" in names
        assert "feishu" in names

    def test_history_endpoint(self, client):
        resp = client.get("/v1/notify/history?limit=5")
        assert resp.status_code == 200
        assert "history" in resp.json()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 11. Notify endpoint (POST /v1/notify)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestNotifyEndpoint:
    @pytest.fixture
    def client(self):
        from tests.helpers import AuthedTestClient
        import server
        return AuthedTestClient(server.app, server.AUTH_TOKEN)

    def test_send_notification(self, client):
        resp = client.post("/v1/notify", json={
            "title": "Test Alert",
            "body": "Something happened",
        })
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["notification"]["title"] == "Test Alert"

    def test_rejects_missing_title(self, client):
        resp = client.post("/v1/notify", json={"body": "no title"})
        assert resp.status_code == 400

    def test_channel_selection(self, client):
        resp = client.post("/v1/notify", json={
            "title": "Selective",
            "body": "Only feishu",
            "channels": ["feishu"],
        })
        assert resp.status_code == 200


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 12. Integration: _queue_feishu_notification delegation
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestFeishuDelegation:
    def test_delegates_to_manager(self):
        import server
        with patch.object(server._notification_manager, "notify") as mock_notify:
            from cortex.notify import Notification
            mock_notify.return_value = Notification(id="test123", title="t")
            result = server._queue_feishu_notification("hello", "world")
            mock_notify.assert_called_once_with(
                title="hello",
                body="world",
                source="feishu_legacy",
                channels=["feishu"],
            )
            assert result == "test123"

    def test_no_direct_file_writes(self):
        import inspect, server
        src = inspect.getsource(server._queue_feishu_notification)
        assert ".write_text" not in src
        assert ".read_text" not in src
        assert "open(" not in src
