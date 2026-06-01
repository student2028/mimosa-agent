"""
Tests for the unified SQLite persistence layer (cortex/db.py).

Covers:
  - CortexDB lifecycle (create, close, re-open)
  - Schema initialization and versioning
  - Session CRUD (upsert, get, list, delete, count)
  - Session index import from legacy JSON
  - Notification CRUD (add, get, count, prune)
  - Thread safety under concurrent access
  - Singleton management (get_db, reset_db)
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

import pytest


@pytest.fixture
def tmp_dir():
    d = tempfile.mkdtemp(prefix="cortex_db_test_")
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def db(tmp_dir):
    from cortex.state.db import CortexDB
    return CortexDB(tmp_dir / "test.db")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 1. CortexDB Lifecycle
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestDBLifecycle:
    def test_db_file_created(self, tmp_dir):
        from cortex.state.db import CortexDB
        db_path = tmp_dir / "lifecycle.db"
        db = CortexDB(db_path)
        assert db_path.exists()
        db.close()

    def test_close_and_reopen(self, tmp_dir):
        from cortex.state.db import CortexDB
        db_path = tmp_dir / "reopen.db"
        db = CortexDB(db_path)
        db.upsert_session("s1", {"title": "test", "created_at": 1.0, "last_active": 1.0})
        db.close()

        db2 = CortexDB(db_path)
        result = db2.get_session("s1")
        assert result is not None
        assert result["title"] == "test"
        db2.close()

    def test_schema_version_stored(self, db):
        conn = db._get_conn()
        row = conn.execute("SELECT value FROM schema_meta WHERE key = 'version'").fetchone()
        assert row is not None
        assert int(row[0]) >= 1

    def test_wal_mode_enabled(self, db):
        conn = db._get_conn()
        row = conn.execute("PRAGMA journal_mode").fetchone()
        assert row[0].lower() == "wal"

    def test_creates_parent_dirs(self, tmp_dir):
        from cortex.state.db import CortexDB
        deep_path = tmp_dir / "a" / "b" / "c" / "deep.db"
        db = CortexDB(deep_path)
        assert deep_path.exists()
        db.close()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 2. Session Index
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestSessionIndex:
    def test_upsert_and_get(self, db):
        db.upsert_session("abc", {
            "title": "Chat 1",
            "mode": "code",
            "model": "gpt-4",
            "agent_id": "agent-x",
            "turn_count": 5,
            "created_at": 100.0,
            "last_active": 200.0,
        })
        s = db.get_session("abc")
        assert s is not None
        assert s["cascade_id"] == "abc"
        assert s["title"] == "Chat 1"
        assert s["mode"] == "code"
        assert s["model"] == "gpt-4"
        assert s["agent_id"] == "agent-x"
        assert s["turn_count"] == 5
        assert s["created_at"] == 100.0
        assert s["last_active"] == 200.0

    def test_upsert_updates_existing(self, db):
        db.upsert_session("upd1", {"title": "v1", "created_at": 1.0, "last_active": 1.0})
        db.upsert_session("upd1", {"title": "v2", "created_at": 1.0, "last_active": 2.0})
        s = db.get_session("upd1")
        assert s["title"] == "v2"
        assert s["last_active"] == 2.0
        assert db.session_count() == 1  # no duplicates

    def test_get_nonexistent(self, db):
        assert db.get_session("nonexistent") is None

    def test_list_sessions_empty(self, db):
        assert db.list_sessions() == []

    def test_list_sessions_ordered(self, db):
        db.upsert_session("old", {"title": "Old", "created_at": 1.0, "last_active": 1.0})
        db.upsert_session("new", {"title": "New", "created_at": 2.0, "last_active": 2.0})
        db.upsert_session("mid", {"title": "Mid", "created_at": 1.5, "last_active": 1.5})
        listed = db.list_sessions()
        assert [s["cascade_id"] for s in listed] == ["new", "mid", "old"]

    def test_delete_session(self, db):
        db.upsert_session("del1", {"title": "x", "created_at": 1.0, "last_active": 1.0})
        assert db.delete_session("del1")
        assert db.get_session("del1") is None
        assert db.session_count() == 0

    def test_delete_nonexistent(self, db):
        assert not db.delete_session("nope")

    def test_session_count(self, db):
        assert db.session_count() == 0
        db.upsert_session("c1", {"created_at": 1.0, "last_active": 1.0})
        assert db.session_count() == 1
        db.upsert_session("c2", {"created_at": 2.0, "last_active": 2.0})
        assert db.session_count() == 2

    def test_import_session_index(self, db):
        legacy = {
            "sess-a": {"title": "A", "mode": "ask", "created_at": 1.0, "last_active": 1.0},
            "sess-b": {"title": "B", "mode": "plan", "created_at": 2.0, "last_active": 2.0},
        }
        count = db.import_session_index(legacy)
        assert count == 2
        assert db.session_count() == 2
        s = db.get_session("sess-a")
        assert s["title"] == "A"
        assert s["mode"] == "ask"

    def test_import_skips_existing(self, db):
        db.upsert_session("exist", {"title": "Original", "created_at": 1.0, "last_active": 1.0})
        legacy = {"exist": {"title": "Overwrite?", "created_at": 1.0, "last_active": 1.0}}
        db.import_session_index(legacy)
        s = db.get_session("exist")
        assert s["title"] == "Original"  # INSERT OR IGNORE preserves

    def test_default_values(self, db):
        db.upsert_session("defaults", {"created_at": 1.0, "last_active": 1.0})
        s = db.get_session("defaults")
        assert s["title"] == ""
        assert s["mode"] == "code"
        assert s["model"] == ""
        assert s["agent_id"] == ""
        assert s["turn_count"] == 0


class TestLegacyDbMigration:
    def _create_legacy_db(self, path: Path, rows: list[tuple]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        import sqlite3

        conn = sqlite3.connect(str(path))
        conn.executescript(
            """
            CREATE TABLE sessions (
                cascade_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'code',
                model TEXT NOT NULL DEFAULT '',
                agent_id TEXT NOT NULL DEFAULT '',
                execution_context TEXT NOT NULL DEFAULT '{}',
                turn_count INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                last_active REAL NOT NULL
            );
            """
        )
        conn.executemany(
            """INSERT INTO sessions
               (cascade_id, title, mode, model, agent_id, execution_context,
                turn_count, created_at, last_active)
               VALUES (?, ?, 'code', '', '', '{}', 0, ?, ?)""",
            rows,
        )
        conn.commit()
        conn.close()

    def test_migrates_legacy_checkpoints_db(self, tmp_dir):
        from cortex.state.db import CortexDB

        main_path = tmp_dir / "cortex.db"
        legacy_path = tmp_dir / "checkpoints" / "cortex.db"
        self._create_legacy_db(
            legacy_path,
            [("legacy-sess", "Legacy Title", 1.0, 2.0)],
        )

        db = CortexDB(main_path)
        sessions = {s["cascade_id"]: s for s in db.list_sessions()}

        assert "legacy-sess" in sessions
        assert sessions["legacy-sess"]["title"] == "Legacy Title"
        assert not legacy_path.exists()
        assert legacy_path.with_name("cortex.db.migrated").exists()

    def test_legacy_migration_upserts_existing_sessions(self, tmp_dir):
        from cortex.state.db import CortexDB

        main_path = tmp_dir / "cortex.db"
        legacy_path = tmp_dir / "checkpoints" / "cortex.db"

        db = CortexDB(main_path)
        db.upsert_session(
            "shared",
            {"title": "Main copy", "created_at": 1.0, "last_active": 1.0},
        )
        db.close()

        self._create_legacy_db(
            legacy_path,
            [
                ("shared", "Legacy copy", 1.0, 5.0),
                ("legacy-only", "Only in legacy", 2.0, 3.0),
            ],
        )

        db2 = CortexDB(main_path)
        sessions = {s["cascade_id"]: s for s in db2.list_sessions()}

        assert sessions["shared"]["title"] == "Legacy copy"
        assert sessions["shared"]["last_active"] == 5.0
        assert sessions["legacy-only"]["title"] == "Only in legacy"
        assert not legacy_path.exists()


class TestNotifications:
    def test_add_and_get(self, db):
        db.add_notification({
            "id": "n1",
            "title": "Alert",
            "body": "Something happened",
            "source": "agent",
            "priority": "high",
            "created_at": 100.0,
            "delivery": {"webhook": True},
        })
        notifs = db.get_notifications(limit=10)
        assert len(notifs) == 1
        assert notifs[0]["id"] == "n1"
        assert notifs[0]["title"] == "Alert"
        assert notifs[0]["body"] == "Something happened"
        assert notifs[0]["delivery"] == {"webhook": True}

    def test_get_ordered_newest_first(self, db):
        for i in range(5):
            db.add_notification({
                "id": f"n{i}", "title": f"T{i}", "body": "b",
                "created_at": float(i),
            })
        notifs = db.get_notifications(limit=3)
        assert len(notifs) == 3
        assert notifs[0]["id"] == "n4"
        assert notifs[2]["id"] == "n2"

    def test_notification_count(self, db):
        assert db.notification_count() == 0
        db.add_notification({"id": "x1", "title": "t", "body": "b", "created_at": 1.0})
        assert db.notification_count() == 1

    def test_prune_notifications(self, db):
        for i in range(10):
            db.add_notification({
                "id": f"prune{i}", "title": "t", "body": "b",
                "created_at": float(i),
            })
        assert db.notification_count() == 10
        pruned = db.prune_notifications(keep=3)
        assert pruned == 7
        assert db.notification_count() == 3
        # Kept the 3 newest
        remaining = db.get_notifications(limit=10)
        ids = {n["id"] for n in remaining}
        assert ids == {"prune7", "prune8", "prune9"}

    def test_prune_when_under_limit(self, db):
        db.add_notification({"id": "x1", "title": "t", "body": "b", "created_at": 1.0})
        assert db.prune_notifications(keep=10) == 0

    def test_content_key_alias(self, db):
        """'content' key should work as alias for 'body'."""
        db.add_notification({
            "id": "alias1", "title": "t", "content": "via content key",
            "created_at": 1.0,
        })
        notifs = db.get_notifications()
        assert notifs[0]["body"] == "via content key"

    def test_delivery_json_parsing(self, db):
        db.add_notification({
            "id": "d1", "title": "t", "body": "b", "created_at": 1.0,
            "delivery": {"ch1": True, "ch2": False},
        })
        notifs = db.get_notifications()
        assert notifs[0]["delivery"]["ch1"] is True
        assert notifs[0]["delivery"]["ch2"] is False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 4. Thread Safety
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestThreadSafety:
    def test_concurrent_session_writes(self, db):
        errors = []

        def write_batch(prefix):
            for i in range(50):
                try:
                    db.upsert_session(f"{prefix}-{i}", {
                        "title": f"{prefix}-{i}",
                        "created_at": float(i),
                        "last_active": float(i),
                    })
                except Exception as e:
                    errors.append(e)

        threads = [threading.Thread(target=write_batch, args=(f"t{t}",)) for t in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert db.session_count() == 200  # 4 * 50

    def test_concurrent_notification_writes(self, db):
        errors = []

        def write_batch(prefix):
            for i in range(50):
                try:
                    db.add_notification({
                        "id": f"{prefix}-{i}",
                        "title": f"notif-{i}",
                        "body": "b",
                        "created_at": time.time(),
                    })
                except Exception as e:
                    errors.append(e)

        threads = [threading.Thread(target=write_batch, args=(f"t{t}",)) for t in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert db.notification_count() == 200

    def test_mixed_reads_and_writes(self, db):
        """Concurrent reads should not block writes and vice versa."""
        errors = []
        db.upsert_session("base", {"title": "base", "created_at": 1.0, "last_active": 1.0})

        def reader():
            for _ in range(100):
                try:
                    db.list_sessions()
                    db.get_session("base")
                except Exception as e:
                    errors.append(e)

        def writer():
            for i in range(100):
                try:
                    db.upsert_session(f"w-{i}", {
                        "title": f"w-{i}",
                        "created_at": float(i),
                        "last_active": float(i),
                    })
                except Exception as e:
                    errors.append(e)

        threads = [
            threading.Thread(target=reader),
            threading.Thread(target=reader),
            threading.Thread(target=writer),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 5. Singleton
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class TestSingleton:
    def test_get_db_creates_file(self, tmp_dir):
        from cortex.state.db import get_db, reset_db
        reset_db()
        db_path = tmp_dir / "singleton.db"
        db = get_db(db_path)
        assert db is not None
        assert db_path.exists()
        reset_db()

    def test_get_db_returns_same_instance(self, tmp_dir):
        from cortex.state.db import get_db, reset_db
        reset_db()
        db1 = get_db(tmp_dir / "s.db")
        db2 = get_db()
        assert db1 is db2
        reset_db()

    def test_reset_db_clears_singleton(self, tmp_dir):
        from cortex.state.db import get_db, reset_db
        reset_db()
        db1 = get_db(tmp_dir / "r.db")
        reset_db()
        db2 = get_db(tmp_dir / "r2.db")
        assert db1 is not db2
        reset_db()
