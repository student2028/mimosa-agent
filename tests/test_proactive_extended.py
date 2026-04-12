"""
Extended tests for Proactive Capabilities — stress, edge-cases & integration.

Supplements test_proactive.py with:
  - Concurrency stress tests (manager, feishu, webhook history)
  - Config persistence round-trip
  - Payload edge cases (unicode, empty, huge)
  - Skills REST API (CRUD)
  - Webhook history pruning
  - Delivery tracking accuracy
  - YAML exotic inputs (emoji, CJK, control chars)
  - Full end-to-end integration flow
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Fixtures
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@pytest.fixture
def tmp_dir():
    d = tempfile.mkdtemp(prefix="cortex_ext_test_")
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def client():
    from tests.helpers import AuthedTestClient
    import server
    return AuthedTestClient(server.app, server.AUTH_TOKEN)


@pytest.fixture(autouse=True)
def cleanup_test_skills():
    yield
    base = Path.home() / ".agents" / "skills"
    for name in (
        "ext-test", "emoji-skill", "cjk-skill", "empty-body-skill",
        "long-desc-skill", "crud-test", "api-save-test", "e2e-skill",
        "unicode-skill", "newline-skill", "tab-skill", "zero-desc",
    ):
        p = base / name
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 13. NotificationManager — concurrency stress
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestNotificationManagerStress:
    def test_concurrent_notify_history_integrity(self):
        """50 threads each sending 10 notifications — history should be consistent."""
        from cortex.notify import NotificationManager

        mgr = NotificationManager()
        errors = []

        def spam(n):
            for i in range(10):
                try:
                    mgr.notify(title=f"t{n}-{i}", body="x")
                except Exception as e:
                    errors.append(e)

        threads = [threading.Thread(target=spam, args=(t,)) for t in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        # History is capped at 500 but 500 were sent
        assert len(mgr._history) <= 500
        # All history entries should have valid structure
        for entry in mgr._history:
            assert "id" in entry
            assert "title" in entry
            assert "delivery" in entry

    def test_concurrent_register_and_notify(self):
        """Register new channels while notifications are firing."""
        from cortex.notify import NotificationManager, NotificationChannel

        class DummyChannel(NotificationChannel):
            def __init__(self, n):
                self._n = n
                self.count = 0

            def name(self):
                return self._n

            def send(self, notification):
                self.count += 1
                return True

        mgr = NotificationManager()
        stop = threading.Event()
        errors = []

        def send_loop():
            while not stop.is_set():
                try:
                    mgr.notify(title="x", body="y")
                except Exception as e:
                    errors.append(e)
                time.sleep(0.01)

        def register_loop():
            for i in range(20):
                mgr.register(DummyChannel(f"dyn_{i}"))
                time.sleep(0.02)

        t1 = threading.Thread(target=send_loop)
        t2 = threading.Thread(target=register_loop)
        t1.start()
        t2.start()
        t2.join()
        stop.set()
        t1.join()

        assert not errors


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 14. FeishuChannel — edge cases
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestFeishuChannelEdgeCases:
    def test_handles_non_list_json(self, tmp_dir):
        """If queue file contains a dict instead of list, reset gracefully."""
        from cortex.notify import FeishuChannel, Notification
        qf = tmp_dir / "q.json"
        qf.write_text('{"not": "a list"}', encoding="utf-8")
        ch = FeishuChannel(queue_file=qf)
        assert ch.send(Notification(title="recover", body="ok")) is True
        data = json.loads(qf.read_text())
        assert isinstance(data, list)
        assert len(data) == 1

    def test_handles_empty_file(self, tmp_dir):
        from cortex.notify import FeishuChannel, Notification
        qf = tmp_dir / "q.json"
        qf.write_text("", encoding="utf-8")
        ch = FeishuChannel(queue_file=qf)
        assert ch.send(Notification(title="empty", body="ok")) is True

    def test_unicode_in_notification(self, tmp_dir):
        from cortex.notify import FeishuChannel, Notification
        ch = FeishuChannel(queue_file=tmp_dir / "q.json")
        ch.send(Notification(title="你好🤖", body="Ñoño café ☕"))
        data = json.loads((tmp_dir / "q.json").read_text())
        assert data[0]["title"] == "你好🤖"
        assert "café" in data[0]["content"]

    def test_temp_file_cleaned_on_success(self, tmp_dir):
        """After atomic write, no .tmp files should linger."""
        from cortex.notify import FeishuChannel, Notification
        ch = FeishuChannel(queue_file=tmp_dir / "q.json")
        for i in range(10):
            ch.send(Notification(title=f"n{i}", body="x"))
        tmp_files = list(tmp_dir.glob("*.tmp"))
        assert len(tmp_files) == 0, f"Leftover temp files: {tmp_files}"

    def test_pruning_preserves_newest(self, tmp_dir):
        from cortex.notify import FeishuChannel, Notification
        qf = tmp_dir / "q.json"
        seed = [{"id": f"id{i}", "title": f"t{i}", "content": "x", "created_at": i}
                for i in range(600)]
        qf.write_text(json.dumps(seed), encoding="utf-8")
        ch = FeishuChannel(queue_file=qf)
        ch.send(Notification(title="newest", body="z"))
        data = json.loads(qf.read_text())
        assert data[-1]["title"] == "newest"
        # Oldest entries should be gone
        titles = {d["title"] for d in data}
        assert "t0" not in titles
        assert "t1" not in titles


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 15. WebhookChannel — payload verification
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestWebhookChannelPayload:
    def test_payload_is_valid_json(self):
        from cortex.notify import WebhookChannel, Notification
        ch = WebhookChannel(url="https://hooks.example.com/test")
        sent_payload = None

        def capture_urlopen(req, **kwargs):
            nonlocal sent_payload
            sent_payload = req.data
            mock_resp = MagicMock()
            mock_resp.status = 200
            mock_resp.__enter__ = MagicMock(return_value=mock_resp)
            mock_resp.__exit__ = MagicMock(return_value=False)
            return mock_resp

        with patch("urllib.request.urlopen", side_effect=capture_urlopen):
            ch.send(Notification(title="verify", body="payload check"))

        parsed = json.loads(sent_payload.decode("utf-8"))
        assert parsed["title"] == "verify"
        assert parsed["body"] == "payload check"
        assert "id" in parsed
        assert "created_at" in parsed

    def test_payload_unicode_safe(self):
        from cortex.notify import WebhookChannel, Notification
        ch = WebhookChannel(url="https://hooks.example.com/test")
        sent_payload = None

        def capture_urlopen(req, **kwargs):
            nonlocal sent_payload
            sent_payload = req.data
            mock_resp = MagicMock()
            mock_resp.status = 200
            mock_resp.__enter__ = MagicMock(return_value=mock_resp)
            mock_resp.__exit__ = MagicMock(return_value=False)
            return mock_resp

        with patch("urllib.request.urlopen", side_effect=capture_urlopen):
            ch.send(Notification(title="中文标题", body="日本語テスト"))

        parsed = json.loads(sent_payload.decode("utf-8"))
        assert parsed["title"] == "中文标题"

    def test_content_type_header_set(self):
        from cortex.notify import WebhookChannel, Notification
        ch = WebhookChannel(url="https://hooks.example.com/test")

        with patch("urllib.request.urlopen") as mock:
            mock_resp = MagicMock()
            mock_resp.status = 200
            mock_resp.__enter__ = MagicMock(return_value=mock_resp)
            mock_resp.__exit__ = MagicMock(return_value=False)
            mock.return_value = mock_resp
            ch.send(Notification(title="t", body="b"))
            req = mock.call_args[0][0]
            assert req.get_header("Content-type") == "application/json"

    def test_timeout_is_set(self):
        from cortex.notify import WebhookChannel, Notification
        ch = WebhookChannel(url="https://hooks.example.com/test")

        with patch("urllib.request.urlopen") as mock:
            mock_resp = MagicMock()
            mock_resp.status = 200
            mock_resp.__enter__ = MagicMock(return_value=mock_resp)
            mock_resp.__exit__ = MagicMock(return_value=False)
            mock.return_value = mock_resp
            ch.send(Notification(title="t", body="b"))
            _, kwargs = mock.call_args
            assert kwargs.get("timeout") == 10


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 16. Delivery tracking accuracy
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestDeliveryTracking:
    def test_delivery_reflects_channel_results(self):
        from cortex.notify import NotificationManager, NotificationChannel

        class SuccessChannel(NotificationChannel):
            def name(self): return "success_ch"
            def send(self, n): return True

        class FailChannel(NotificationChannel):
            def name(self): return "fail_ch"
            def send(self, n): return False

        class DisabledChannel(NotificationChannel):
            def name(self): return "disabled_ch"
            def is_enabled(self): return False
            def send(self, n): return True  # shouldn't be called

        mgr = NotificationManager()
        mgr.register(SuccessChannel())
        mgr.register(FailChannel())
        mgr.register(DisabledChannel())
        mgr.notify(title="track", body="x")

        history = mgr.get_history(limit=1)
        d = history[0]["delivery"]
        assert d["success_ch"] is True
        assert d["fail_ch"] is False
        assert d["disabled_ch"] is False

    def test_delivery_records_exception_as_false(self):
        from cortex.notify import NotificationManager, NotificationChannel

        class CrashChannel(NotificationChannel):
            def name(self): return "crash"
            def send(self, n): raise ValueError("boom")

        mgr = NotificationManager()
        mgr.register(CrashChannel())
        mgr.notify(title="survive", body="x")

        history = mgr.get_history(limit=1)
        assert history[0]["delivery"]["crash"] is False

    def test_filtered_channel_not_in_delivery(self):
        from cortex.notify import NotificationManager, NotificationChannel

        class ChA(NotificationChannel):
            def name(self): return "a"
            def send(self, n): return True

        class ChB(NotificationChannel):
            def name(self): return "b"
            def send(self, n): return True

        mgr = NotificationManager()
        mgr.register(ChA())
        mgr.register(ChB())
        mgr.notify(title="partial", body="x", channels=["a"])

        history = mgr.get_history(limit=1)
        assert history[0]["delivery"]["a"] is True
        assert history[0]["delivery"]["b"] is False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 17. CreateSkillTool — exotic YAML inputs
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestCreateSkillYAMLExotic:
    @pytest.fixture
    def tool_and_ctx(self):
        from cortex.tools.extra_tools import CreateSkillTool
        from cortex.tools.base import ExecutionContext
        return CreateSkillTool(), ExecutionContext(workspace_paths=["/tmp"])

    def test_emoji_in_description(self, tool_and_ctx):
        import yaml
        tool, ctx = tool_and_ctx
        desc = "Deploy 🚀 with ❤️ and 🔥"
        r = tool.execute({"Name": "emoji-skill", "Description": desc, "Instructions": "x"}, ctx)
        assert r.success
        p = Path.home() / ".agents" / "skills" / "emoji-skill" / "SKILL.md"
        parsed = yaml.safe_load(p.read_text().split("---")[1])
        assert parsed["description"] == desc

    def test_cjk_in_description(self, tool_and_ctx):
        import yaml
        tool, ctx = tool_and_ctx
        desc = "自动部署工具：支持中文、日本語、한국어"
        r = tool.execute({"Name": "cjk-skill", "Description": desc, "Instructions": "x"}, ctx)
        assert r.success
        p = Path.home() / ".agents" / "skills" / "cjk-skill" / "SKILL.md"
        parsed = yaml.safe_load(p.read_text().split("---")[1])
        assert parsed["description"] == desc

    def test_long_description(self, tool_and_ctx):
        import yaml
        tool, ctx = tool_and_ctx
        desc = "A" * 5000
        r = tool.execute({"Name": "long-desc-skill", "Description": desc, "Instructions": "x"}, ctx)
        assert r.success
        p = Path.home() / ".agents" / "skills" / "long-desc-skill" / "SKILL.md"
        parsed = yaml.safe_load(p.read_text().split("---")[1])
        assert len(parsed["description"]) == 5000

    def test_yaml_injection_attempt(self, tool_and_ctx):
        """description containing YAML directives should be safely escaped."""
        import yaml
        tool, ctx = tool_and_ctx
        desc = "---\nname: hacked\ndescription: evil\n---"
        r = tool.execute({"Name": "ext-test", "Description": desc, "Instructions": "x"}, ctx)
        assert r.success
        p = Path.home() / ".agents" / "skills" / "ext-test" / "SKILL.md"
        content = p.read_text()

        # Parse frontmatter properly: first '---' line opens, second '---' line closes
        lines = content.split("\n")
        in_fm = False
        fm_lines = []
        for line in lines:
            if line.strip() == "---":
                if not in_fm:
                    in_fm = True
                    continue
                else:
                    break
            if in_fm:
                fm_lines.append(line)
        parsed = yaml.safe_load("\n".join(fm_lines))

        # The frontmatter should have our name, not the injected one
        assert parsed["name"] == "ext-test"
        # The description should contain the raw dashes as data, not interpreted as YAML
        assert "hacked" in parsed["description"]

    def test_backslash_in_description(self, tool_and_ctx):
        import yaml
        tool, ctx = tool_and_ctx
        desc = r"Path is C:\Users\test\file.txt"
        r = tool.execute({"Name": "ext-test", "Description": desc, "Instructions": "x"}, ctx)
        assert r.success
        p = Path.home() / ".agents" / "skills" / "ext-test" / "SKILL.md"
        parsed = yaml.safe_load(p.read_text().split("---")[1])
        assert "Users" in parsed["description"]

    def test_newlines_preserved_in_instructions(self, tool_and_ctx):
        tool, ctx = tool_and_ctx
        instructions = "# Step 1\n\nDo something.\n\n# Step 2\n\nDo another thing.\n"
        r = tool.execute({"Name": "newline-skill", "Description": "d", "Instructions": instructions}, ctx)
        assert r.success
        p = Path.home() / ".agents" / "skills" / "newline-skill" / "SKILL.md"
        content = p.read_text()
        # Instructions should be after the closing ---
        after_frontmatter = content.split("---", 2)[2]
        assert "# Step 1" in after_frontmatter
        assert "# Step 2" in after_frontmatter


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 18. Skills REST API (CRUD)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestSkillsAPI:
    def test_list_skills(self, client):
        resp = client.get("/v1/skills")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    def test_create_and_read_skill(self, client):
        # Create via POST
        resp = client.post("/v1/skills", json={
            "name": "api-save-test",
            "content": "---\nname: api-save-test\ndescription: test\n---\n# Hello",
        })
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

        # Read back via GET
        resp2 = client.get("/v1/skills/api-save-test")
        assert resp2.status_code == 200
        assert "# Hello" in resp2.json()["content"]

    def test_delete_skill(self, client):
        # Create
        client.post("/v1/skills", json={"name": "crud-test", "content": "x"})
        # Delete
        resp = client.delete("/v1/skills/crud-test")
        assert resp.status_code == 200
        # Should be gone
        resp2 = client.get("/v1/skills/crud-test")
        assert resp2.status_code == 404

    def test_get_nonexistent_skill(self, client):
        resp = client.get("/v1/skills/nonexistent-skill-xyz")
        assert resp.status_code == 404

    def test_invalid_skill_name_rejected(self, client):
        resp = client.get("/v1/skills/../../../etc/passwd")
        assert resp.status_code in (400, 404, 422)

    def test_dotdot_name_rejected(self, client):
        resp = client.post("/v1/skills", json={
            "name": "../../etc/passwd",
            "content": "evil",
        })
        assert resp.status_code == 400


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 19. Webhook endpoint — payload edge cases
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestWebhookPayloadEdgeCases:
    def test_empty_payload(self, client):
        resp = client.post("/v1/webhook", json={"event_type": "test"})
        assert resp.status_code == 200

    def test_unicode_event_type(self, client):
        resp = client.post("/v1/webhook", json={
            "event_type": "代码推送",
            "source": "码云",
            "payload": {"msg": "你好"},
        })
        assert resp.status_code == 200
        assert resp.json()["event_type"] == "代码推送"

    def test_large_payload_truncated(self, client):
        """Payload > 4000 chars should be truncated in prompt but accepted."""
        big_payload = {"data": "x" * 5000}
        resp = client.post("/v1/webhook", json={
            "event_type": "big_event",
            "payload": big_payload,
        })
        assert resp.status_code == 200

    def test_custom_prompt(self, client):
        resp = client.post("/v1/webhook", json={
            "event_type": "custom",
            "prompt": "Just summarize this event",
        })
        assert resp.status_code == 200

    def test_non_dict_payload(self, client):
        """Payload can be a string instead of dict."""
        resp = client.post("/v1/webhook", json={
            "event_type": "string_payload",
            "payload": "just a string",
        })
        assert resp.status_code == 200

    def test_list_payload(self, client):
        resp = client.post("/v1/webhook", json={
            "event_type": "list_payload",
            "payload": [1, 2, 3],
        })
        assert resp.status_code == 200


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 20. Webhook history endpoint
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestWebhookHistory:
    def test_history_recorded_after_trigger(self, client):
        client.post("/v1/webhook", json={"event_type": "hist_test", "source": "pytest"})
        resp = client.get("/v1/webhook/history?limit=5")
        assert resp.status_code == 200
        events = resp.json()["events"]
        assert any(e.get("event_type") == "hist_test" for e in events)

    def test_history_limit(self, client):
        resp = client.get("/v1/webhook/history?limit=2")
        assert resp.status_code == 200
        assert len(resp.json()["events"]) <= 2

    def test_history_has_cascade_id(self, client):
        resp1 = client.post("/v1/webhook", json={"event_type": "cascade_check"})
        cascade_id = resp1.json()["cascade_id"]
        resp2 = client.get("/v1/webhook/history?limit=1")
        events = resp2.json()["events"]
        assert any(e.get("cascade_id") == cascade_id for e in events)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 21. Config persistence round-trip
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestConfigPersistence:
    def test_webhook_config_persisted(self, client, tmp_dir):
        """Setting webhook URL via API should persist to config.json."""
        import server
        # Point CONFIG_FILE to tmp for isolation
        original = server.CONFIG_FILE
        server.CONFIG_FILE = tmp_dir / "config.json"
        try:
            resp = client.post("/v1/notify/config", json={
                "webhook_url": "https://hooks.slack.com/test",
                "webhook_headers": {"X-Custom": "value"},
            })
            assert resp.status_code == 200

            # File should exist and contain our config
            assert server.CONFIG_FILE.exists()
            data = json.loads(server.CONFIG_FILE.read_text())
            assert data["notifications"]["webhook_url"] == "https://hooks.slack.com/test"
            assert data["notifications"]["webhook_headers"]["X-Custom"] == "value"
        finally:
            server.CONFIG_FILE = original

    def test_config_preserves_existing_keys(self, client, tmp_dir):
        """Saving webhook config shouldn't clobber other config keys."""
        import server
        original = server.CONFIG_FILE
        server.CONFIG_FILE = tmp_dir / "config.json"
        try:
            # Pre-populate with other config
            server.CONFIG_FILE.write_text(json.dumps({
                "existing_key": "keep_me",
                "notifications": {"old_field": "preserve"},
            }))
            client.post("/v1/notify/config", json={
                "webhook_url": "https://hooks.example.com/x",
            })
            data = json.loads(server.CONFIG_FILE.read_text())
            assert data["existing_key"] == "keep_me"
            assert data["notifications"]["webhook_url"] == "https://hooks.example.com/x"
        finally:
            server.CONFIG_FILE = original


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 22. SSRF guard — comprehensive coverage
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestSSRFGuardComprehensive:
    @pytest.mark.parametrize("url,expected", [
        ("https://hooks.slack.com/services/xxx", True),
        ("http://example.com/webhook", True),
        ("http://localhost/", False),
        ("http://LOCALHOST:8080/", False),
        ("http://127.0.0.1/", False),
        ("http://127.0.0.1:3000/api", False),
        ("http://169.254.169.254/latest/meta-data/", False),
        ("http://169.254.1.1/", False),
        ("ftp://evil.com/file", False),
        ("file:///etc/passwd", False),
        ("javascript:alert(1)", False),
        ("data:text/html,<h1>evil</h1>", False),
        ("http://my-localhost-server.com/", False),  # contains "localhost"
        ("https://safe-host.com:443/hook", True),
    ])
    def test_ssrf_filter(self, url, expected):
        from cortex.notify import WebhookChannel
        ch = WebhookChannel(url=url)
        assert ch._is_safe_url(url) is expected, f"URL: {url}"


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 23. NotifyUserTool — edge cases
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestNotifyUserToolEdgeCases:
    def test_whitespace_only_title_rejected(self):
        from cortex.tools.extra_tools import NotifyUserTool
        from cortex.tools.base import ExecutionContext
        tool = NotifyUserTool()
        ctx = ExecutionContext(workspace_paths=["/tmp"])
        r = tool.execute({"Title": "   ", "Body": "content"}, ctx)
        assert not r.success

    def test_whitespace_only_body_rejected(self):
        from cortex.tools.extra_tools import NotifyUserTool
        from cortex.tools.base import ExecutionContext
        tool = NotifyUserTool()
        ctx = ExecutionContext(workspace_paths=["/tmp"])
        r = tool.execute({"Title": "ok", "Body": "   \n  "}, ctx)
        assert not r.success

    def test_priority_passed_through(self):
        from cortex.tools.extra_tools import NotifyUserTool
        from cortex.tools.base import ExecutionContext
        from cortex.notify import NotificationManager

        mgr = NotificationManager()
        ctx = ExecutionContext(workspace_paths=["/tmp"])
        ctx.metadata["notification_manager"] = mgr

        tool = NotifyUserTool()
        tool.execute({"Title": "urgent", "Body": "fix now", "Priority": "high"}, ctx)

        history = mgr.get_history(limit=1)
        assert history[0]["priority"] == "high"

    def test_source_is_agent(self):
        from cortex.tools.extra_tools import NotifyUserTool
        from cortex.tools.base import ExecutionContext
        from cortex.notify import NotificationManager

        mgr = NotificationManager()
        ctx = ExecutionContext(workspace_paths=["/tmp"])
        ctx.metadata["notification_manager"] = mgr

        tool = NotifyUserTool()
        tool.execute({"Title": "src", "Body": "x"}, ctx)

        history = mgr.get_history(limit=1)
        assert history[0]["source"] == "agent"


class TestNotifyWeChatToolEdgeCases:
    def test_priority_passed_through(self, tmp_dir):
        from cortex.notify import NotificationManager, WeChatChannel
        from cortex.tools.base import ExecutionContext
        from cortex.tools.extra_tools import NotifyWeChatTool

        queue_file = tmp_dir / "wechat_queue.json"
        mgr = NotificationManager()
        mgr.register(WeChatChannel(queue_file=queue_file))
        ctx = ExecutionContext(workspace_paths=["/tmp"])
        ctx.metadata["notification_manager"] = mgr

        tool = NotifyWeChatTool()
        tool.execute({"Title": "urgent", "Body": "fix now", "Priority": "high"}, ctx)

        history = mgr.get_history(limit=1)
        assert history[0]["priority"] == "high"
        assert history[0]["delivery"]["wechat"] is True

    def test_whitespace_validation(self):
        from cortex.tools.base import ExecutionContext
        from cortex.tools.extra_tools import NotifyWeChatTool

        tool = NotifyWeChatTool()
        ctx = ExecutionContext(workspace_paths=["/tmp"])

        empty_title = tool.execute({"Title": "   ", "Body": "content"}, ctx)
        empty_body = tool.execute({"Title": "ok", "Body": "   \n  "}, ctx)

        assert not empty_title.success
        assert not empty_body.success


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 24. Notification endpoint — edge cases
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestNotifyEndpointEdgeCases:
    def test_body_key_alias(self, client):
        """Both 'body' and 'content' keys should work."""
        resp = client.post("/v1/notify", json={
            "title": "alias test",
            "content": "via content key",
        })
        assert resp.status_code == 200
        assert resp.json()["notification"]["body"] == "via content key"

    def test_source_field(self, client):
        resp = client.post("/v1/notify", json={
            "title": "src test",
            "body": "x",
            "source": "scheduler",
        })
        assert resp.status_code == 200
        assert resp.json()["notification"]["source"] == "scheduler"

    def test_priority_field(self, client):
        resp = client.post("/v1/notify", json={
            "title": "prio",
            "body": "x",
            "priority": "high",
        })
        assert resp.status_code == 200
        assert resp.json()["notification"]["priority"] == "high"

    def test_invalid_channel_doesnt_crash(self, client):
        resp = client.post("/v1/notify", json={
            "title": "bad ch",
            "body": "x",
            "channels": ["nonexistent_channel"],
        })
        # Should succeed (just no delivery)
        assert resp.status_code == 200


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 25. Integration: end-to-end flow
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestEndToEnd:
    def test_create_skill_then_discover(self):
        """Create a skill via tool, then verify it's discoverable via API."""
        from cortex.tools.extra_tools import CreateSkillTool
        from cortex.tools.base import ExecutionContext
        from cortex.skills import discover_skills

        tool = CreateSkillTool()
        ctx = ExecutionContext(workspace_paths=["/tmp"])
        r = tool.execute({
            "Name": "e2e-skill",
            "Description": "End to end test skill",
            "Instructions": "# Step 1\nDo the thing.\n",
        }, ctx)
        assert r.success

        # Should be discoverable
        skills = discover_skills(Path.home() / ".agents" / "skills")
        names = [s.name for s in skills]
        assert "e2e-skill" in names

        # Content should include instructions
        skill = next(s for s in skills if s.name == "e2e-skill")
        assert "Do the thing" in Path(skill.path).read_text()

    def test_notify_and_check_history(self):
        """Send notification via manager, verify history reflects delivery status."""
        from cortex.notify import NotificationManager, NotificationChannel

        class AlwaysOK(NotificationChannel):
            def name(self): return "ok_ch"
            def send(self, n): return True

        class AlwaysFail(NotificationChannel):
            def name(self): return "fail_ch"
            def send(self, n): return False

        mgr = NotificationManager()
        mgr.register(AlwaysOK())
        mgr.register(AlwaysFail())

        n = mgr.notify(title="e2e", body="integration", source="test", priority="high")
        assert n.id

        h = mgr.get_history(limit=1)[0]
        assert h["title"] == "e2e"
        assert h["source"] == "test"
        assert h["priority"] == "high"
        assert h["delivery"]["ok_ch"] is True
        assert h["delivery"]["fail_ch"] is False

    def test_webhook_trigger_and_history(self, client):
        """POST webhook, then verify history has the event."""
        resp = client.post("/v1/webhook", json={
            "event_type": "e2e_event",
            "source": "integration_test",
            "payload": {"key": "val"},
        })
        assert resp.status_code == 200
        cid = resp.json()["cascade_id"]

        hist = client.get("/v1/webhook/history?limit=10").json()
        events = hist["events"]
        match = [e for e in events if e.get("cascade_id") == cid]
        assert len(match) == 1
        assert match[0]["event_type"] == "e2e_event"
        assert match[0]["source"] == "integration_test"
