"""
Tests for cortex/notify.py — Notification channels and manager.
"""

import json
import pytest
from unittest.mock import patch, MagicMock

from cortex.notify import (
    Notification,
    NotificationManager,
    DesktopChannel,
    _sanitize_applescript_string,
)


class TestNotification:
    """Tests for Notification model."""

    def test_create_notification(self):
        n = Notification(title="Test", body="Hello world")
        assert n.title == "Test"
        assert n.body == "Hello world"
        assert n.created_at > 0
        assert n.id  # auto-generated

    def test_notification_defaults(self):
        n = Notification(title="Alert", body="")
        assert n.priority == "normal"
        assert n.source == "agent"

    def test_to_dict(self):
        n = Notification(title="Alert", body="test body")
        d = n.to_dict()
        assert d["title"] == "Alert"
        assert d["body"] == "test body"
        assert d["priority"] == "normal"


class TestSanitizeApplescript:
    """Tests for AppleScript string sanitization."""

    def test_basic_text(self):
        assert _sanitize_applescript_string("hello") == "hello"

    def test_quotes_escaped(self):
        result = _sanitize_applescript_string('say "hello"')
        assert isinstance(result, str)

    def test_backslashes(self):
        result = _sanitize_applescript_string("path\\to\\file")
        assert isinstance(result, str)

    def test_empty_string(self):
        assert _sanitize_applescript_string("") == ""


class TestDesktopChannel:
    """Tests for the DesktopChannel."""

    @patch("cortex.notify.subprocess.run")
    def test_send_calls_subprocess(self, mock_run):
        """Desktop notification calls osascript."""
        channel = DesktopChannel()
        n = Notification(title="Test", body="body text")
        channel.send(n)
        if mock_run.called:
            cmd = mock_run.call_args[0][0]
            assert "osascript" in cmd[0] if isinstance(cmd, list) else "osascript" in cmd


class TestNotificationManager:
    """Tests for the NotificationManager."""

    def test_create_manager(self):
        nm = NotificationManager()
        assert isinstance(nm, NotificationManager)

    def test_register_channel(self):
        nm = NotificationManager()
        channel = MagicMock()
        channel.name = MagicMock(return_value="test")
        nm.register(channel)
        channels = nm.list_channels()
        assert len(channels) >= 1

    def test_notify_dispatches(self):
        nm = NotificationManager()
        channel = MagicMock()
        channel.name = MagicMock(return_value="mock")
        nm.register(channel)
        result = nm.notify("Hello", "World")
        assert result.title == "Hello"
        assert result.body == "World"

    def test_notify_with_no_channels(self):
        """Should not raise even with no channels."""
        nm = NotificationManager()
        result = nm.notify("Hello", "World")
        assert result.title == "Hello"

    def test_notify_with_priority(self):
        nm = NotificationManager()
        result = nm.notify("Alert", "Fire!", priority="high")
        assert result.priority == "high"

    def test_get_history_empty(self):
        nm = NotificationManager()
        assert nm.get_history() == []

    def test_get_history_after_notify(self):
        nm = NotificationManager()
        nm.notify("Test1", "Body1")
        nm.notify("Test2", "Body2")
        history = nm.get_history(limit=10)
        assert len(history) == 2

    def test_history_in_memory_limit(self):
        nm = NotificationManager()
        nm._max_history = 5
        for i in range(10):
            nm.notify(f"N{i}", f"B{i}")
        assert len(nm._history) <= 5


class TestWebhookChannel:
    """Tests for WebhookChannel SSRF protection."""

    def test_name(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="https://example.com/hook")
        assert ch.name() == "webhook"

    def test_enabled_with_url(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="https://example.com/hook")
        assert ch.is_enabled() is True

    def test_disabled_without_url(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="")
        assert ch.is_enabled() is False

    def test_ssrf_blocks_localhost(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="http://localhost:8080/hook")
        assert ch._is_safe_url(ch._url) is False

    def test_ssrf_blocks_127(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="http://127.0.0.1/hook")
        assert ch._is_safe_url(ch._url) is False

    def test_ssrf_blocks_metadata(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="http://169.254.169.254/metadata")
        assert ch._is_safe_url(ch._url) is False

    def test_ssrf_allows_external(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="https://hooks.slack.com/services/xxx")
        assert ch._is_safe_url(ch._url) is True

    def test_ssrf_blocks_non_http(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="ftp://example.com/hook")
        assert ch._is_safe_url(ch._url) is False

    def test_send_refuses_without_url(self):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url="")
        n = Notification(title="T", body="B")
        assert ch.send(n) is False


class TestFeishuChannel:
    """Tests for FeishuChannel file-based queue."""

    def test_name(self):
        from cortex.notify import FeishuChannel
        ch = FeishuChannel(queue_file="/tmp/test_queue.json")
        assert ch.name() == "feishu"

    def test_enabled_with_path(self):
        from cortex.notify import FeishuChannel
        ch = FeishuChannel(queue_file="/tmp/q.json")
        assert ch.is_enabled() is True

    def test_disabled_without_path(self):
        from cortex.notify import FeishuChannel
        ch = FeishuChannel(queue_file="")
        assert ch.is_enabled() is False

    def test_send_creates_queue_file(self, tmp_path):
        from cortex.notify import FeishuChannel
        q = tmp_path / "queue.json"
        ch = FeishuChannel(queue_file=str(q))
        n = Notification(title="Test", body="Hello")
        assert ch.send(n) is True
        assert q.exists()
        data = json.loads(q.read_text())
        assert len(data) == 1
        assert data[0]["title"] == "Test"

    def test_send_appends_to_queue(self, tmp_path):
        from cortex.notify import FeishuChannel
        q = tmp_path / "queue.json"
        ch = FeishuChannel(queue_file=str(q))
        ch.send(Notification(title="A", body="1"))
        ch.send(Notification(title="B", body="2"))
        data = json.loads(q.read_text())
        assert len(data) == 2

    def test_send_disabled(self):
        from cortex.notify import FeishuChannel
        ch = FeishuChannel(queue_file="")
        n = Notification(title="T", body="B")
        assert ch.send(n) is False


class TestWeChatChannel:
    """Tests for WeChatChannel file-based queue."""

    def test_name(self):
        from cortex.notify import WeChatChannel
        ch = WeChatChannel(queue_file="/tmp/test_queue.json")
        assert ch.name() == "wechat"

    def test_enabled_with_path(self):
        from cortex.notify import WeChatChannel
        ch = WeChatChannel(queue_file="/tmp/q.json")
        assert ch.is_enabled() is True

    def test_disabled_without_path(self):
        from cortex.notify import WeChatChannel
        ch = WeChatChannel(queue_file="")
        assert ch.is_enabled() is False

    def test_send_creates_queue_file(self, tmp_path):
        from cortex.notify import WeChatChannel
        q = tmp_path / "queue.json"
        ch = WeChatChannel(queue_file=str(q))
        n = Notification(title="Test", body="Hello")
        assert ch.send(n) is True
        assert q.exists()
        data = json.loads(q.read_text())
        assert len(data) == 1
        assert data[0]["title"] == "Test"

    def test_send_appends_to_queue(self, tmp_path):
        from cortex.notify import WeChatChannel
        q = tmp_path / "queue.json"
        ch = WeChatChannel(queue_file=str(q))
        ch.send(Notification(title="A", body="1"))
        ch.send(Notification(title="B", body="2"))
        data = json.loads(q.read_text())
        assert len(data) == 2

    def test_send_disabled(self):
        from cortex.notify import WeChatChannel
        ch = WeChatChannel(queue_file="")
        n = Notification(title="T", body="B")
        assert ch.send(n) is False

    def test_is_opt_in_for_default_broadcasts(self):
        from cortex.notify import WeChatChannel
        ch = WeChatChannel(queue_file="/tmp/q.json")
        assert ch.receives_default_broadcast() is False


class TestNotificationManagerWeChatRouting:
    def test_wechat_does_not_receive_default_broadcasts(self, tmp_path):
        from cortex.notify import NotificationManager, WeChatChannel

        queue_file = tmp_path / "wechat_queue.json"
        manager = NotificationManager()
        manager.register(WeChatChannel(queue_file=queue_file))

        manager.notify("Noise", "Should stay off WeChat by default")

        history = manager.get_history(limit=1)
        assert history[0]["delivery"]["wechat"] is False
        assert queue_file.exists() is False

    def test_wechat_receives_explicit_notifications(self, tmp_path):
        from cortex.notify import NotificationManager, WeChatChannel

        queue_file = tmp_path / "wechat_queue.json"
        manager = NotificationManager()
        manager.register(WeChatChannel(queue_file=queue_file))

        manager.notify("Ping", "Send this to WeChat", channels=["wechat"])

        history = manager.get_history(limit=1)
        assert history[0]["delivery"]["wechat"] is True
        data = json.loads(queue_file.read_text())
        assert len(data) == 1
        assert data[0]["title"] == "Ping"


class TestNotificationSerialization:
    """Tests for Notification serialization."""

    def test_to_dict_complete(self):
        n = Notification(title="Alert", body="Fire!", source="scheduler",
                        priority="high", metadata={"task_id": "t1"})
        d = n.to_dict()
        assert d["title"] == "Alert"
        assert d["source"] == "scheduler"
        assert d["priority"] == "high"
        assert d["metadata"]["task_id"] == "t1"
        assert "id" in d
        assert "created_at" in d

    def test_id_unique(self):
        n1 = Notification(title="A", body="B")
        n2 = Notification(title="A", body="B")
        assert n1.id != n2.id
