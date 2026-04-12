"""
Multi-channel notification manager.

Supports:
  - Desktop (macOS osascript)
  - Webhook (POST to external URL)
  - Feishu (via existing notify queue)
  - WeChat (via existing notify queue)

Configuration stored in .cortex/config.json under "notifications" key.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import uuid
import urllib.request
import urllib.error
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class Notification:
    """A single notification payload."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    title: str = ""
    body: str = ""
    source: str = "agent"       # agent | scheduler | webhook | manual
    priority: str = "normal"    # low | normal | high
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "body": self.body,
            "source": self.source,
            "priority": self.priority,
            "created_at": self.created_at,
            "metadata": self.metadata,
        }


class NotificationChannel(ABC):
    """Base class for notification channels."""

    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def send(self, notification: Notification) -> bool: ...

    def is_enabled(self) -> bool:
        return True

    def receives_default_broadcast(self) -> bool:
        """Whether this channel should receive notifications when no channel filter is specified."""
        return True


def _sanitize_applescript_string(text: str) -> str:
    """Sanitize text for safe embedding in AppleScript double-quoted strings.

    AppleScript string escaping: backslash and double-quote must be escaped.
    Also strip control characters that could cause syntax errors.
    """
    sanitized = text.replace("\\", "\\\\").replace('"', '\\"')
    # Remove control chars except newline/tab
    sanitized = "".join(
        c for c in sanitized
        if c in ("\n", "\t") or (ord(c) >= 32)
    )
    return sanitized


class DesktopChannel(NotificationChannel):
    """macOS desktop notification via osascript."""

    def name(self) -> str:
        return "desktop"

    def send(self, notification: Notification) -> bool:
        try:
            title = _sanitize_applescript_string(notification.title[:100])
            body = _sanitize_applescript_string(notification.body[:200])
            script = (
                f'display notification "{body}" '
                f'with title "🤖 Cortex" subtitle "{title}"'
            )
            result = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, timeout=5,
            )
            if result.returncode != 0:
                logger.warning(
                    "Desktop notification failed (rc=%d): %s",
                    result.returncode, result.stderr.decode(errors="replace")[:200],
                )
                return False
            logger.info("Desktop notification sent: %s", notification.title[:50])
            return True
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            logger.warning("Desktop notification failed: %s", e)
            return False


class WebhookChannel(NotificationChannel):
    """POST notification to an external webhook URL.

    Uses native urllib.request.urlopen. Execute via ThreadPool to avoid blocking.
    Includes basic SSRF protection to block local/metadata IP ranges.
    """

    def __init__(self, url: str = "", headers: dict[str, str] | None = None):
        self._url = url
        self._headers = headers or {}

    def name(self) -> str:
        return "webhook"

    def is_enabled(self) -> bool:
        return bool(self._url)
        
    def _is_safe_url(self, url: str) -> bool:
        """Basic SSRF guard for outbound webhooks."""
        url_lower = url.lower()
        if "localhost" in url_lower or "127.0.0.1" in url_lower or "169.254" in url_lower:
            return False
        if not url_lower.startswith(("http://", "https://")):
            return False
        return True

    def send(self, notification: Notification) -> bool:
        if not self._url:
            return False
        if not self._is_safe_url(self._url):
            logger.warning("Webhook URL rejected by SSRF filter: %s", self._url)
            return False
            
        try:
            payload = json.dumps(notification.to_dict(), ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(self._url, data=payload, method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("User-Agent", "Cortex-Agent/1.0")
            for k, v in self._headers.items():
                req.add_header(k, v)
                
            with urllib.request.urlopen(req, timeout=10) as response:
                status = response.status
                logger.info("Webhook notification sent to %s: HTTP %s", self._url, status)
                return status < 400
        except (OSError, ConnectionError, TimeoutError) as e:
            logger.warning("Webhook notification failed: %s", e)
            return False


class FeishuChannel(NotificationChannel):
    """Feishu notification via the existing notify queue file.

    Uses atomic write (tmp + rename) to avoid partial-write corruption
    when multiple concurrent tasks enqueue notifications.
    """

    def __init__(self, queue_file: str | Path = ""):
        self._queue_file = Path(queue_file) if queue_file else None
        self._lock = threading.Lock()

    def name(self) -> str:
        return "feishu"

    def is_enabled(self) -> bool:
        return self._queue_file is not None

    def send(self, notification: Notification) -> bool:
        return _enqueue_notification(
            queue_file=self._queue_file,
            lock=self._lock,
            notification=notification,
            channel_label="Feishu",
        )


class WeChatChannel(NotificationChannel):
    """WeChat notification via the notify queue file consumed by wechat-channel."""

    def __init__(self, queue_file: str | Path = ""):
        self._queue_file = Path(queue_file) if queue_file else None
        self._lock = threading.Lock()

    def name(self) -> str:
        return "wechat"

    def is_enabled(self) -> bool:
        return self._queue_file is not None

    def receives_default_broadcast(self) -> bool:
        return False

    def send(self, notification: Notification) -> bool:
        return _enqueue_notification(
            queue_file=self._queue_file,
            lock=self._lock,
            notification=notification,
            channel_label="WeChat",
        )


def _enqueue_notification(
    queue_file: Path | None,
    lock: threading.Lock,
    notification: Notification,
    channel_label: str,
) -> bool:
    if not queue_file:
        return False

    with lock:
        try:
            queue_file.parent.mkdir(parents=True, exist_ok=True)
            queue: list[dict] = []
            if queue_file.exists():
                try:
                    existing = json.loads(queue_file.read_text("utf-8"))
                    if isinstance(existing, list):
                        queue = existing
                except (OSError, json.JSONDecodeError, ValueError):
                    pass

            # Pre-prune if too large to avoid O(N) infinity growth
            max_queue_size = 500
            if len(queue) >= max_queue_size:
                queue = queue[-(max_queue_size - 1):]

            queue.append({
                "id": notification.id,
                "title": notification.title,
                "content": notification.body,
                "created_at": int(notification.created_at * 1000),
            })
            # Atomic write via tmp + rename
            dir_name = str(queue_file.parent)
            with tempfile.NamedTemporaryFile(
                "w", dir=dir_name, suffix=".tmp",
                delete=False, encoding="utf-8",
            ) as tmp:
                json.dump(queue, tmp, ensure_ascii=False, indent=2)
                tmp_path = tmp.name
            os.replace(tmp_path, str(queue_file))
            logger.info("%s notification queued: %s", channel_label, notification.title[:50])
            return True
        except OSError as e:
            logger.warning("%s notification queue failed: %s", channel_label, e)
            return False


class NotificationManager:
    """Unified notification dispatcher across all channels.

    Thread-safe: uses a lock to protect history mutations since the manager
    may be called from the asyncio event loop, executor worker threads,
    and the scheduler concurrently.
    """

    def __init__(self, db=None) -> None:
        self._channels: dict[str, NotificationChannel] = {}
        self._history: list[dict] = []  # In-memory fallback
        self._max_history = 500
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="notify")
        self._db = db  # Optional CortexDB instance for persistence

    def register(self, channel: NotificationChannel) -> None:
        self._channels[channel.name()] = channel
        logger.info("Notification channel registered: %s", channel.name())

    def get_channel(self, name: str) -> NotificationChannel | None:
        return self._channels.get(name)

    def list_channels(self) -> list[dict]:
        return [
            {"name": ch.name(), "enabled": ch.is_enabled()}
            for ch in self._channels.values()
        ]

    def notify(
        self,
        title: str,
        body: str,
        source: str = "agent",
        priority: str = "normal",
        channels: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Notification:
        """Send a notification to all enabled channels (or specified subset)."""
        notif = Notification(
            title=title,
            body=body,
            source=source,
            priority=priority,
            metadata=metadata or {},
        )

        results: dict[str, bool] = {}
        
        # Parallel fan-out dispatch to avoid serial blocking cascades
        def _dispatch(name: str, ch: NotificationChannel) -> tuple[str, bool]:
            try:
                if not ch.is_enabled():
                    return name, False
                if channels:
                    if name not in channels:
                        return name, False
                elif not ch.receives_default_broadcast():
                    return name, False
                return name, ch.send(notif)
            except Exception as e:
                logger.warning("Channel %s raised: %s", name, e)
                return name, False

        futures = [
            self._executor.submit(_dispatch, name, ch)
            for name, ch in self._channels.items()
        ]
        for f in futures:
            name, ok = f.result(timeout=30)
            results[name] = ok

        record = {**notif.to_dict(), "delivery": results}

        # Persist to SQLite if available, else in-memory
        if self._db is not None:
            try:
                self._db.add_notification(record)
            except (OSError, TypeError, ValueError) as e:
                logger.warning("Failed to persist notification: %s", e)
                with self._lock:
                    self._history.append(record)
        else:
            with self._lock:
                self._history.append(record)
                if len(self._history) > self._max_history:
                    self._history = self._history[-self._max_history:]

        logger.info(
            "Notification dispatched: %s → %s",
            title[:50], {k: "✓" if v else "✗" for k, v in results.items()},
        )
        return notif

    def get_history(self, limit: int = 20) -> list[dict]:
        if self._db is not None:
            try:
                return self._db.get_notifications(limit=limit)
            except (OSError, TypeError, ValueError) as e:
                logger.warning("Failed to read notification history: %s", e)
        with self._lock:
            return list(reversed(self._history[-limit:]))

    def set_db(self, db) -> None:
        """Attach a CortexDB instance for persistent notification storage."""
        self._db = db
        logger.info("NotificationManager persistence enabled via CortexDB")
