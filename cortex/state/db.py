"""
Cortex unified SQLite persistence layer.

Single database file at .cortex/cortex.db with WAL mode for concurrent access.
SessionManager writes to this file; checkpoints/ holds trajectory JSON only.
Legacy checkpoints/cortex.db is migrated into the main file on first open.
All tables share the same connection with thread-safe locking.

Design:
  - WAL journal mode for concurrent reads during writes
  - Foreign keys enabled
  - Schema versioning via schema_meta table
  - Thread-safe via threading.Lock on all write operations
  - Lazy initialization (tables created on first access)
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 6

_SCHEMA_SQL = """
-- Schema versioning
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Session index (replaces session_index.json)
CREATE TABLE IF NOT EXISTS sessions (
    cascade_id   TEXT PRIMARY KEY,
    title        TEXT NOT NULL DEFAULT '',
    mode         TEXT NOT NULL DEFAULT 'code',
    model        TEXT NOT NULL DEFAULT '',
    agent_id     TEXT NOT NULL DEFAULT '',
    execution_context TEXT NOT NULL DEFAULT '{}',
    turn_count   INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL,
    last_active  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_last_active
    ON sessions(last_active DESC);

-- Notification history (replaces in-memory list)
CREATE TABLE IF NOT EXISTS notifications (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'agent',
    priority    TEXT NOT NULL DEFAULT 'normal',
    created_at  REAL NOT NULL,
    delivery    TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_notifications_created
    ON notifications(created_at DESC);

-- Chat history (replaces localStorage)
CREATE TABLE IF NOT EXISTS chats (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT 'New chat',
    cascade_id  TEXT NOT NULL DEFAULT '',
    agent_id    TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chats_updated
    ON chats(updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id  TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role     TEXT NOT NULL,
    content  TEXT NOT NULL DEFAULT '',
    seq      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_chat_seq
    ON chat_messages(chat_id, seq);

-- Schedules (background tasks for agents)
CREATE TABLE IF NOT EXISTS schedules (
    id            TEXT PRIMARY KEY,
    cascade_id    TEXT NOT NULL,
    agent_id      TEXT NOT NULL,
    prompt        TEXT NOT NULL,
    cron_expr     TEXT,
    max_iterations INTEGER,
    iterations    INTEGER NOT NULL DEFAULT 0,
    next_run      REAL NOT NULL,
    created_at    REAL NOT NULL,
    cancel_on_wakeup INTEGER NOT NULL DEFAULT 0,
    enabled         INTEGER NOT NULL DEFAULT 1,
    title           TEXT NOT NULL DEFAULT '',
    metadata_json   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_schedules_next_run
    ON schedules(next_run ASC);
"""


class CortexDB:
    """Centralized SQLite store with WAL mode and thread-safe access.

    Usage:
        db = CortexDB(".cortex/cortex.db")
        db.upsert_session("abc123", {"title": "Chat", ...})
        sessions = db.list_sessions()
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._ensure_db()

    def _ensure_db(self) -> None:
        """Create database file and initialize schema if needed."""
        os.makedirs(os.path.dirname(self._db_path) or ".", exist_ok=True)
        conn = self._get_conn()
        # Check schema version
        try:
            row = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'version'"
            ).fetchone()
            current_version = int(row[0]) if row else 0
        except sqlite3.OperationalError:
            current_version = 0

        if current_version < _SCHEMA_VERSION:
            with self._lock:
                conn.executescript(_SCHEMA_SQL)
                self._migrate_schema(conn, current_version)
                conn.execute(
                    "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)",
                    ("version", str(_SCHEMA_VERSION)),
                )
                conn.commit()
                logger.info(
                    "CortexDB schema initialized (v%d) at %s",
                    _SCHEMA_VERSION, self._db_path,
                )
        self._migrate_legacy_db()

    def _migrate_legacy_db(self) -> None:
        """Migrate sessions from legacy checkpoints/cortex.db into this database."""
        old_db_path = os.path.join(os.path.dirname(self._db_path), "checkpoints", "cortex.db")
        if not os.path.exists(old_db_path):
            return
        try:
            legacy_conn = sqlite3.connect(old_db_path)
            legacy_conn.row_factory = sqlite3.Row
            try:
                has_sessions = legacy_conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'"
                ).fetchone()
                if not has_sessions:
                    legacy_conn.close()
                    os.rename(old_db_path, old_db_path + ".migrated")
                    return
                rows = legacy_conn.execute("SELECT * FROM sessions").fetchall()
            finally:
                legacy_conn.close()

            for row in rows:
                self.upsert_session(
                    row["cascade_id"],
                    {
                        "title": row["title"],
                        "mode": row["mode"],
                        "model": row["model"],
                        "agent_id": row["agent_id"],
                        "execution_context": row["execution_context"],
                        "turn_count": row["turn_count"],
                        "created_at": row["created_at"],
                        "last_active": row["last_active"],
                    },
                )

            os.rename(old_db_path, old_db_path + ".migrated")
            logger.info(
                "Migrated %d session(s) from legacy checkpoints/cortex.db into %s",
                len(rows),
                self._db_path,
            )
        except Exception as e:
            logger.warning("Failed to migrate old checkpoints/cortex.db: %s", e)

    def _migrate_schema(self, conn: sqlite3.Connection, current_version: int) -> None:
        """Apply additive migrations for older databases."""
        if current_version < 3:
            session_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(sessions)").fetchall()
            }
            if "execution_context" not in session_cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN execution_context TEXT NOT NULL DEFAULT '{}'"
                )

        if current_version < 4:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS schedules (
                id            TEXT PRIMARY KEY,
                cascade_id    TEXT NOT NULL,
                agent_id      TEXT NOT NULL,
                prompt        TEXT NOT NULL,
                cron_expr     TEXT,
                max_iterations INTEGER,
                iterations    INTEGER NOT NULL DEFAULT 0,
                next_run      REAL NOT NULL,
                created_at    REAL NOT NULL,
                cancel_on_wakeup INTEGER NOT NULL DEFAULT 0
            );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_schedules_next_run ON schedules(next_run ASC);")

        if current_version < 5:
            schedule_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(schedules)").fetchall()
            }
            if "cancel_on_wakeup" not in schedule_cols:
                conn.execute(
                    "ALTER TABLE schedules ADD COLUMN cancel_on_wakeup INTEGER NOT NULL DEFAULT 0"
                )

        if current_version < 6:
            schedule_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(schedules)").fetchall()
            }
            if "enabled" not in schedule_cols:
                conn.execute(
                    "ALTER TABLE schedules ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1"
                )
            if "title" not in schedule_cols:
                conn.execute(
                    "ALTER TABLE schedules ADD COLUMN title TEXT NOT NULL DEFAULT ''"
                )
            if "metadata_json" not in schedule_cols:
                conn.execute(
                    "ALTER TABLE schedules ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}'"
                )

    def _get_conn(self) -> sqlite3.Connection:
        """Get or create the SQLite connection (thread-safe, reentrant)."""
        if self._conn is None:
            self._conn = sqlite3.connect(
                self._db_path,
                check_same_thread=False,
                timeout=10.0,
            )
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.row_factory = sqlite3.Row
        return self._conn

    def close(self) -> None:
        """Close the database connection."""
        if self._conn:
            self._conn.close()
            self._conn = None

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # Session Index
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    def upsert_session(self, cascade_id: str, meta: dict[str, Any]) -> None:
        """Insert or update a session index entry."""
        ctx = meta.get("execution_context", {})
        if isinstance(ctx, str):
            ctx_json = ctx or "{}"
        else:
            ctx_json = json.dumps(ctx or {}, ensure_ascii=False)
        with self._lock:
            self._get_conn().execute(
                """INSERT INTO sessions
                   (cascade_id, title, mode, model, agent_id, execution_context, turn_count, created_at, last_active)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(cascade_id) DO UPDATE SET
                       title = excluded.title,
                       mode = excluded.mode,
                       model = excluded.model,
                       agent_id = excluded.agent_id,
                       execution_context = excluded.execution_context,
                       turn_count = excluded.turn_count,
                       last_active = excluded.last_active
                """,
                (
                    cascade_id,
                    meta.get("title", ""),
                    meta.get("mode", "code"),
                    meta.get("model", ""),
                    meta.get("agent_id", ""),
                    ctx_json,
                    meta.get("turn_count", 0),
                    meta.get("created_at", 0.0),
                    meta.get("last_active", 0.0),
                ),
            )
            self._get_conn().commit()

    def get_session(self, cascade_id: str) -> dict[str, Any] | None:
        """Get a single session by ID."""
        row = self._get_conn().execute(
            "SELECT * FROM sessions WHERE cascade_id = ?", (cascade_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_sessions(self) -> list[dict[str, Any]]:
        """List all sessions ordered by last_active (newest first)."""
        rows = self._get_conn().execute(
            "SELECT * FROM sessions ORDER BY last_active DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_session(self, cascade_id: str) -> bool:
        """Delete a session from the index. Returns True if deleted."""
        with self._lock:
            cursor = self._get_conn().execute(
                "DELETE FROM sessions WHERE cascade_id = ?", (cascade_id,)
            )
            self._get_conn().commit()
            return cursor.rowcount > 0

    def session_count(self) -> int:
        """Total number of sessions in the index."""
        row = self._get_conn().execute("SELECT COUNT(*) FROM sessions").fetchone()
        return row[0] if row else 0

    def import_session_index(self, index: dict[str, dict]) -> int:
        """Bulk import from legacy session_index.json. Returns count imported."""
        imported = 0
        with self._lock:
            conn = self._get_conn()
            for cascade_id, meta in index.items():
                conn.execute(
                    """INSERT OR IGNORE INTO sessions
                       (cascade_id, title, mode, model, agent_id, turn_count, created_at, last_active)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cascade_id,
                        meta.get("title", f"Cascade {cascade_id[:8]}"),
                        meta.get("mode", "code"),
                        meta.get("model", ""),
                        meta.get("agent_id", ""),
                        meta.get("turn_count", 0),
                        meta.get("created_at", 0.0),
                        meta.get("last_active", 0.0),
                    ),
                )
                imported += 1
            conn.commit()
        logger.info("Imported %d sessions from legacy JSON index", imported)
        return imported

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # Notification History
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    def add_notification(self, notification: dict[str, Any]) -> None:
        """Record a notification with delivery results."""
        with self._lock:
            self._get_conn().execute(
                """INSERT OR REPLACE INTO notifications
                   (id, title, body, source, priority, created_at, delivery)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    notification.get("id", ""),
                    notification.get("title", ""),
                    notification.get("body", notification.get("content", "")),
                    notification.get("source", "agent"),
                    notification.get("priority", "normal"),
                    notification.get("created_at", 0.0),
                    json.dumps(notification.get("delivery", {})),
                ),
            )
            self._get_conn().commit()

    def get_notifications(self, limit: int = 20) -> list[dict[str, Any]]:
        """Get recent notifications (newest first)."""
        rows = self._get_conn().execute(
            "SELECT * FROM notifications ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            try:
                d["delivery"] = json.loads(d["delivery"])
            except (json.JSONDecodeError, TypeError):
                d["delivery"] = {}
            result.append(d)
        return result

    def notification_count(self) -> int:
        """Total number of stored notifications."""
        row = self._get_conn().execute("SELECT COUNT(*) FROM notifications").fetchone()
        return row[0] if row else 0

    def prune_notifications(self, keep: int = 500) -> int:
        """Remove oldest notifications beyond the keep limit."""
        total = self.notification_count()
        if total <= keep:
            return 0
        with self._lock:
            cursor = self._get_conn().execute(
                """DELETE FROM notifications WHERE id IN (
                       SELECT id FROM notifications
                       ORDER BY created_at ASC
                       LIMIT ?
                   )""",
                (total - keep,),
            )
            self._get_conn().commit()
            return cursor.rowcount


    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # Chat History
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    def list_chats(self, limit: int = 200) -> list[dict[str, Any]]:
        """List all chats ordered by updated_at (newest first), without messages."""
        rows = self._get_conn().execute(
            "SELECT * FROM chats ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_chat(self, chat_id: str) -> dict[str, Any] | None:
        """Get a single chat with its messages."""
        row = self._get_conn().execute(
            "SELECT * FROM chats WHERE id = ?", (chat_id,)
        ).fetchone()
        if not row:
            return None
        chat = dict(row)
        chat["messages"] = self.get_chat_messages(chat_id)
        return chat

    def upsert_chat(self, chat_id: str, meta: dict[str, Any]) -> None:
        """Insert or update a chat (metadata only, no messages)."""
        with self._lock:
            self._get_conn().execute(
                """INSERT INTO chats (id, title, cascade_id, agent_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       title = excluded.title,
                       cascade_id = excluded.cascade_id,
                       agent_id = excluded.agent_id,
                       updated_at = excluded.updated_at
                """,
                (
                    chat_id,
                    meta.get("title", "New chat"),
                    meta.get("cascade_id", meta.get("cascadeId", "")),
                    meta.get("agent_id", meta.get("agentId", "")),
                    meta.get("created_at", meta.get("createdAt", 0.0)),
                    meta.get("updated_at", meta.get("updatedAt", 0.0)),
                ),
            )
            self._get_conn().commit()

    def delete_chat(self, chat_id: str) -> bool:
        """Delete a chat and its messages (CASCADE). Returns True if deleted."""
        with self._lock:
            cursor = self._get_conn().execute(
                "DELETE FROM chats WHERE id = ?", (chat_id,)
            )
            self._get_conn().commit()
            return cursor.rowcount > 0

    def get_chat_messages(self, chat_id: str) -> list[dict[str, Any]]:
        """Get messages for a chat ordered by sequence."""
        rows = self._get_conn().execute(
            "SELECT role, content FROM chat_messages WHERE chat_id = ? ORDER BY seq",
            (chat_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def set_chat_messages(
        self, chat_id: str, messages: list[dict[str, Any]]
    ) -> None:
        """Replace all messages for a chat."""
        with self._lock:
            conn = self._get_conn()
            conn.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,))
            for i, msg in enumerate(messages):
                conn.execute(
                    "INSERT INTO chat_messages (chat_id, role, content, seq) VALUES (?, ?, ?, ?)",
                    (
                        chat_id,
                        msg.get("role", "user"),
                        msg.get("content", ""),
                        i,
                    ),
                )
            conn.commit()


    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # Schedules (Cron / Timers)
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    def add_schedule(self, schedule: dict[str, Any]) -> None:
        """Insert or update a schedule."""
        with self._lock:
            self._get_conn().execute(
                """INSERT INTO schedules
                   (id, cascade_id, agent_id, prompt, cron_expr, max_iterations, iterations,
                    next_run, created_at, cancel_on_wakeup, enabled, title, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       cascade_id = excluded.cascade_id,
                       agent_id = excluded.agent_id,
                       prompt = excluded.prompt,
                       cron_expr = excluded.cron_expr,
                       max_iterations = excluded.max_iterations,
                       iterations = excluded.iterations,
                       next_run = excluded.next_run,
                       cancel_on_wakeup = excluded.cancel_on_wakeup,
                       enabled = excluded.enabled,
                       title = excluded.title,
                       metadata_json = excluded.metadata_json
                """,
                (
                    schedule.get("id", ""),
                    schedule.get("cascade_id", ""),
                    schedule.get("agent_id", ""),
                    schedule.get("prompt", ""),
                    schedule.get("cron_expr"),
                    schedule.get("max_iterations"),
                    schedule.get("iterations", 0),
                    schedule.get("next_run", 0.0),
                    schedule.get("created_at", 0.0),
                    1 if schedule.get("cancel_on_wakeup") else 0,
                    1 if schedule.get("enabled", True) else 0,
                    schedule.get("title", ""),
                    schedule.get("metadata_json", "{}"),
                ),
            )
            self._get_conn().commit()

    def get_schedule(self, schedule_id: str) -> dict[str, Any] | None:
        """Load a single schedule by id."""
        row = self._get_conn().execute(
            "SELECT * FROM schedules WHERE id = ?", (schedule_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_due_schedules(self, now: float) -> list[dict[str, Any]]:
        """Get enabled schedules that are due to run."""
        rows = self._get_conn().execute(
            "SELECT * FROM schedules WHERE enabled = 1 AND next_run <= ? ORDER BY next_run ASC",
            (now,),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_schedule_next_run(self, schedule_id: str, next_run: float, iterations: int) -> None:
        """Update next_run and increment iterations."""
        with self._lock:
            self._get_conn().execute(
                "UPDATE schedules SET next_run = ?, iterations = ? WHERE id = ?",
                (next_run, iterations, schedule_id),
            )
            self._get_conn().commit()

    def delete_schedule(self, schedule_id: str) -> bool:
        """Delete a schedule. Returns True if deleted."""
        with self._lock:
            cursor = self._get_conn().execute(
                "DELETE FROM schedules WHERE id = ?", (schedule_id,)
            )
            self._get_conn().commit()
            return cursor.rowcount > 0

    def delete_schedules_on_wakeup(self, cascade_id: str) -> int:
        """Delete all schedules marked with cancel_on_wakeup for a given cascade_id."""
        with self._lock:
            cursor = self._get_conn().execute(
                "DELETE FROM schedules WHERE cascade_id = ? AND cancel_on_wakeup = 1",
                (cascade_id,)
            )
            self._get_conn().commit()
            return cursor.rowcount

    def list_schedules(self, cascade_id: str | None = None) -> list[dict[str, Any]]:
        """List schedules, optionally filtered by cascade_id."""
        if cascade_id:
            rows = self._get_conn().execute(
                "SELECT * FROM schedules WHERE cascade_id = ? ORDER BY next_run ASC",
                (cascade_id,),
            ).fetchall()
        else:
            rows = self._get_conn().execute(
                "SELECT * FROM schedules ORDER BY next_run ASC"
            ).fetchall()
        return [dict(r) for r in rows]

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Module-level singleton
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

_global_db: CortexDB | None = None
_db_lock = threading.Lock()


def get_db(db_path: str | Path = "") -> CortexDB:
    """Get or create the global CortexDB singleton.

    Default path: .cortex/cortex.db (relative to CWD).
    Prefer initializing via bootstrap_mimosa_state() so SessionManager shares
    the same instance.
    """
    global _global_db
    if _global_db is None:
        with _db_lock:
            if _global_db is None:
                if not db_path:
                    db_path = os.path.join(".cortex", "cortex.db")
                _global_db = CortexDB(db_path)
                logger.info("Global CortexDB initialized: %s", db_path)
    elif db_path and str(db_path) != _global_db._db_path:
        logger.warning(
            "get_db called with path %r but singleton already uses %r — keeping original",
            db_path,
            _global_db._db_path,
        )
    return _global_db


def reset_db() -> None:
    """Reset the global singleton (for testing)."""
    global _global_db
    with _db_lock:
        if _global_db is not None:
            _global_db.close()
            _global_db = None
