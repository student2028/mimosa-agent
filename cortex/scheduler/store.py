"""
Scheduler persistence — SQLite-backed store with WAL mode + async wrappers.

Surpasses moltbot's JSON-file approach:
  • Atomic writes via SQLite transactions
  • Concurrent readers via WAL mode
  • Structured querying of dispatch history
  • Async wrappers to avoid blocking the event loop
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any

from cortex.scheduler.state import DispatchRecord, DispatchStatus, JobState, UserSchedule

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 6

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_state (
    work_item_id      TEXT PRIMARY KEY,
    arena_id          TEXT NOT NULL,
    last_run_at       REAL,
    next_run_at       REAL,
    running_at        REAL,
    last_status       TEXT NOT NULL DEFAULT '',
    last_error        TEXT NOT NULL DEFAULT '',
    last_duration_ms  REAL NOT NULL DEFAULT 0,
    consecutive_errors INTEGER NOT NULL DEFAULT 0,
    total_runs        INTEGER NOT NULL DEFAULT 0,
    updated_at        REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_job_state_arena
    ON job_state(arena_id);
CREATE INDEX IF NOT EXISTS idx_job_state_next_run
    ON job_state(next_run_at);

CREATE TABLE IF NOT EXISTS dispatch_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    arena_id          TEXT NOT NULL,
    work_item_id      TEXT NOT NULL,
    work_item_title   TEXT NOT NULL DEFAULT '',
    agent_name        TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'ok',
    error             TEXT NOT NULL DEFAULT '',
    messages_generated INTEGER NOT NULL DEFAULT 0,
    duration_ms       REAL NOT NULL DEFAULT 0,
    dispatched_at     REAL NOT NULL,
    consecutive_errors INTEGER NOT NULL DEFAULT 0,
    retry_after_s     REAL
);

CREATE INDEX IF NOT EXISTS idx_dispatch_log_dispatched
    ON dispatch_log(dispatched_at DESC);
CREATE INDEX IF NOT EXISTS idx_dispatch_log_work_item
    ON dispatch_log(work_item_id);

CREATE TABLE IF NOT EXISTS schedules (
    id              TEXT PRIMARY KEY,
    type            TEXT NOT NULL DEFAULT 'task',
    title           TEXT NOT NULL DEFAULT '',
    prompt          TEXT NOT NULL DEFAULT '',
    time            TEXT NOT NULL DEFAULT '09:00',
    date            TEXT NOT NULL DEFAULT '',
    repeat          TEXT NOT NULL DEFAULT 'daily',
    schedule_kind   TEXT NOT NULL DEFAULT 'simple',
    cron_expr       TEXT NOT NULL DEFAULT '',
    timezone        TEXT NOT NULL DEFAULT '',
    interval_s      REAL NOT NULL DEFAULT 0,
    run_at          REAL NOT NULL DEFAULT 0,
    next_run_at     REAL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    notify_feishu   INTEGER NOT NULL DEFAULT 0,
    last_run_at     REAL,
    cascade_id      TEXT NOT NULL DEFAULT '',
    max_runs        INTEGER NOT NULL DEFAULT 0,
    total_runs      INTEGER NOT NULL DEFAULT 0,
    source          TEXT NOT NULL DEFAULT 'manual',
    category        TEXT NOT NULL DEFAULT '',
    metadata        TEXT NOT NULL DEFAULT '{}',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
"""


class SchedulerStore:
    """SQLite-backed persistence for scheduler state and dispatch history.

    All public methods have both sync and async variants.  The async
    variants (prefixed ``a``) run the sync version in a thread-pool
    executor so they never block the event loop.
    """

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None
        self._db_lock = threading.Lock()  # Serialise all SQLite ops across threads
        self._ensure_schema()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(
                str(self.db_path),
                timeout=10,
                isolation_level="DEFERRED",
                check_same_thread=False,
            )
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
        return self._conn

    def _ensure_schema(self) -> None:
        conn = self._get_conn()
        conn.executescript(_SCHEMA_SQL)

        # Check existing schema version for migration
        try:
            row = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'version'"
            ).fetchone()
            old_version = int(row["value"]) if row else 0
        except (OSError, ValueError, sqlite3.OperationalError):
            old_version = 0

        # Migrate v2 → v3: add new schedule columns
        if old_version < 3:
            _new_cols = {
                "schedule_kind": "TEXT NOT NULL DEFAULT 'simple'",
                "cron_expr": "TEXT NOT NULL DEFAULT ''",
                "timezone": "TEXT NOT NULL DEFAULT ''",
                "interval_s": "REAL NOT NULL DEFAULT 0",
                "run_at": "REAL NOT NULL DEFAULT 0",
                "next_run_at": "REAL",
            }
            for col_name, col_def in _new_cols.items():
                try:
                    conn.execute(
                        f"ALTER TABLE schedules ADD COLUMN {col_name} {col_def}"
                    )
                    logger.info("scheduler store: added column schedules.%s", col_name)
                except sqlite3.OperationalError:
                    pass  # Column already exists

        # Migrate v3 → v4: add cascade_id
        if old_version < 4:
            try:
                conn.execute("ALTER TABLE schedules ADD COLUMN cascade_id TEXT NOT NULL DEFAULT ''")
                logger.info("scheduler store: added column schedules.cascade_id")
            except sqlite3.OperationalError:
                pass  # Column already exists
                
        # Migrate v4 → v5: add max_runs and total_runs
        if old_version < 5:
            try:
                conn.execute("ALTER TABLE schedules ADD COLUMN max_runs INTEGER NOT NULL DEFAULT 0")
                conn.execute("ALTER TABLE schedules ADD COLUMN total_runs INTEGER NOT NULL DEFAULT 0")
                logger.info("scheduler store: added columns schedules.max_runs and schedules.total_runs")
            except sqlite3.OperationalError:
                pass  # Columns already exist

        # Migrate v5 → v6: add proactive planner metadata columns
        if old_version < 6:
            _new_cols = {
                "source": "TEXT NOT NULL DEFAULT 'manual'",
                "category": "TEXT NOT NULL DEFAULT ''",
                "metadata": "TEXT NOT NULL DEFAULT '{}'",
            }
            for col_name, col_def in _new_cols.items():
                try:
                    conn.execute(
                        f"ALTER TABLE schedules ADD COLUMN {col_name} {col_def}"
                    )
                    logger.info("scheduler store: added column schedules.%s", col_name)
                except sqlite3.OperationalError:
                    pass

        conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES (?, ?)",
            ("version", str(_SCHEMA_VERSION)),
        )
        conn.commit()
        logger.debug("scheduler store: schema ensured at %s (v%d)", self.db_path, _SCHEMA_VERSION)

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ── Async wrapper helper ────────────────────────────────────────

    async def _run_sync(self, fn, *args, **kwargs):
        """Run a synchronous method in the default executor (thread pool)."""
        import anyio
        return await anyio.to_thread.run_sync(partial(fn, *args, **kwargs))

    # ── Job State CRUD ──────────────────────────────────────────────

    def save_job_state(self, js: JobState) -> None:
        with self._db_lock:
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO job_state
                    (work_item_id, arena_id, last_run_at, next_run_at, running_at,
                     last_status, last_error, last_duration_ms,
                     consecutive_errors, total_runs, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(work_item_id) DO UPDATE SET
                    arena_id=excluded.arena_id,
                    last_run_at=excluded.last_run_at,
                    next_run_at=excluded.next_run_at,
                    running_at=excluded.running_at,
                    last_status=excluded.last_status,
                    last_error=excluded.last_error,
                    last_duration_ms=excluded.last_duration_ms,
                    consecutive_errors=excluded.consecutive_errors,
                    total_runs=excluded.total_runs,
                    updated_at=excluded.updated_at
                """,
                (
                    js.work_item_id,
                    js.arena_id,
                    js.last_run_at,
                    js.next_run_at,
                    js.running_at,
                    js.last_status,
                    js.last_error,
                    js.last_duration_ms,
                    js.consecutive_errors,
                    js.total_runs,
                    time.time(),
                ),
            )
            conn.commit()

    async def asave_job_state(self, js: JobState) -> None:
        await self._run_sync(self.save_job_state, js)

    def load_job_state(self, work_item_id: str) -> JobState | None:
        with self._db_lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT * FROM job_state WHERE work_item_id = ?",
                (work_item_id,),
            ).fetchone()
        if not row:
            return None
        return self._row_to_job_state(row)

    async def aload_job_state(self, work_item_id: str) -> JobState | None:
        return await self._run_sync(self.load_job_state, work_item_id)

    def load_all_job_states(self) -> list[JobState]:
        with self._db_lock:
            conn = self._get_conn()
            rows = conn.execute("SELECT * FROM job_state ORDER BY next_run_at").fetchall()
        return [self._row_to_job_state(r) for r in rows]

    async def aload_all_job_states(self) -> list[JobState]:
        return await self._run_sync(self.load_all_job_states)

    def load_all_job_states_map(self) -> dict[str, JobState]:
        """Load all job states into a dict keyed by work_item_id (for batch lookups)."""
        return {js.work_item_id: js for js in self.load_all_job_states()}

    async def aload_all_job_states_map(self) -> dict[str, JobState]:
        return await self._run_sync(self.load_all_job_states_map)

    def load_stale_running(self) -> list[JobState]:
        """Find jobs with a running_at marker (stale from crash)."""
        with self._db_lock:
            conn = self._get_conn()
            rows = conn.execute(
                "SELECT * FROM job_state WHERE running_at IS NOT NULL",
            ).fetchall()
        return [self._row_to_job_state(r) for r in rows]

    async def aload_stale_running(self) -> list[JobState]:
        return await self._run_sync(self.load_stale_running)

    def clear_running_marker(self, work_item_id: str) -> None:
        with self._db_lock:
            conn = self._get_conn()
            conn.execute(
                "UPDATE job_state SET running_at = NULL, updated_at = ? WHERE work_item_id = ?",
                (time.time(), work_item_id),
            )
            conn.commit()

    async def aclear_running_marker(self, work_item_id: str) -> None:
        await self._run_sync(self.clear_running_marker, work_item_id)

    def delete_job_state(self, work_item_id: str) -> None:
        with self._db_lock:
            conn = self._get_conn()
            conn.execute("DELETE FROM job_state WHERE work_item_id = ?", (work_item_id,))
            conn.commit()

    def _row_to_job_state(self, row: sqlite3.Row) -> JobState:
        return JobState(
            work_item_id=row["work_item_id"],
            arena_id=row["arena_id"],
            last_run_at=row["last_run_at"],
            next_run_at=row["next_run_at"],
            running_at=row["running_at"],
            last_status=row["last_status"] or "",
            last_error=row["last_error"] or "",
            last_duration_ms=row["last_duration_ms"] or 0.0,
            consecutive_errors=row["consecutive_errors"] or 0,
            total_runs=row["total_runs"] or 0,
        )

    # ── Dispatch Log ────────────────────────────────────────────────

    def append_dispatch_log(self, record: DispatchRecord) -> None:
        with self._db_lock:
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO dispatch_log
                    (arena_id, work_item_id, work_item_title, agent_name,
                     status, error, messages_generated, duration_ms,
                     dispatched_at, consecutive_errors, retry_after_s)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.arena_id,
                    record.work_item_id,
                    record.work_item_title,
                    record.agent_name,
                    record.status.value,
                    record.error,
                    record.messages_generated,
                    record.duration_ms,
                    record.dispatched_at,
                    record.consecutive_errors,
                    record.retry_after_s,
                ),
            )
            conn.commit()

    async def aappend_dispatch_log(self, record: DispatchRecord) -> None:
        await self._run_sync(self.append_dispatch_log, record)

    def query_dispatch_log(
        self,
        *,
        limit: int = 50,
        work_item_id: str | None = None,
        arena_id: str | None = None,
    ) -> list[dict[str, Any]]:
        conditions: list[str] = []
        params: list[Any] = []
        if work_item_id:
            conditions.append("work_item_id = ?")
            params.append(work_item_id)
        if arena_id:
            conditions.append("arena_id = ?")
            params.append(arena_id)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        sql = f"SELECT * FROM dispatch_log {where} ORDER BY dispatched_at DESC LIMIT ?"
        params.append(limit)
        with self._db_lock:
            conn = self._get_conn()
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def dispatch_log_stats(self) -> dict[str, Any]:
        with self._db_lock:
            conn = self._get_conn()
            row = conn.execute(
                """
                SELECT
                    COUNT(*) as total,
                    SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) as ok_count,
                    SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) as error_count,
                    SUM(CASE WHEN status = 'timeout' THEN 1 ELSE 0 END) as timeout_count,
                    AVG(duration_ms) as avg_duration_ms,
                    MAX(dispatched_at) as last_dispatch_at
                FROM dispatch_log
                """,
            ).fetchone()
        if not row:
            return {"total": 0}
        return {
            "total": row["total"],
            "ok_count": row["ok_count"] or 0,
            "error_count": row["error_count"] or 0,
            "timeout_count": row["timeout_count"] or 0,
            "avg_duration_ms": round(row["avg_duration_ms"] or 0, 2),
            "last_dispatch_at": row["last_dispatch_at"],
        }

    async def adispatch_log_stats(self) -> dict[str, Any]:
        return await self._run_sync(self.dispatch_log_stats)

    def prune_old_logs(self, keep_days: int = 30) -> int:
        """Delete dispatch logs older than keep_days. Returns count deleted."""
        with self._db_lock:
            conn = self._get_conn()
            cutoff = time.time() - (keep_days * 86400)
            cursor = conn.execute(
                "DELETE FROM dispatch_log WHERE dispatched_at < ?",
                (cutoff,),
            )
            conn.commit()
            return cursor.rowcount

    # ── User Schedules CRUD ─────────────────────────────────────────

    def save_schedule(self, s: UserSchedule) -> None:
        """Insert or update a user schedule."""
        with self._db_lock:
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO schedules
                    (id, type, title, prompt, time, date, repeat,
                     schedule_kind, cron_expr, timezone, interval_s, run_at, next_run_at,
                     enabled, notify_feishu, last_run_at, cascade_id, max_runs, total_runs,
                     source, category, metadata, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    type=excluded.type,
                    title=excluded.title,
                    prompt=excluded.prompt,
                    time=excluded.time,
                    date=excluded.date,
                    repeat=excluded.repeat,
                    schedule_kind=excluded.schedule_kind,
                    cron_expr=excluded.cron_expr,
                    timezone=excluded.timezone,
                    interval_s=excluded.interval_s,
                    run_at=excluded.run_at,
                    next_run_at=excluded.next_run_at,
                    enabled=excluded.enabled,
                    notify_feishu=excluded.notify_feishu,
                    last_run_at=excluded.last_run_at,
                    cascade_id=excluded.cascade_id,
                    max_runs=excluded.max_runs,
                    total_runs=excluded.total_runs,
                    source=excluded.source,
                    category=excluded.category,
                    metadata=excluded.metadata,
                    updated_at=excluded.updated_at
                """,
                (
                    s.id, s.type, s.title, s.prompt, s.time, s.date, s.repeat,
                    s.schedule_kind, s.cron_expr, s.timezone, s.interval_s, s.run_at,
                    s.next_run_at,
                    int(s.enabled), int(s.notify_feishu), s.last_run_at, s.cascade_id,
                    s.max_runs, s.total_runs,
                    s.source, s.category, json.dumps(s.metadata or {}, ensure_ascii=False, sort_keys=True),
                    s.created_at, time.time(),
                ),
            )
            conn.commit()

    async def asave_schedule(self, s: UserSchedule) -> None:
        await self._run_sync(self.save_schedule, s)

    def load_schedule(self, schedule_id: str) -> UserSchedule | None:
        with self._db_lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT * FROM schedules WHERE id = ?", (schedule_id,),
            ).fetchone()
        if not row:
            return None
        return self._row_to_schedule(row)

    async def aload_schedule(self, schedule_id: str) -> UserSchedule | None:
        return await self._run_sync(self.load_schedule, schedule_id)

    def list_schedules(self) -> list[UserSchedule]:
        with self._db_lock:
            conn = self._get_conn()
            rows = conn.execute(
                "SELECT * FROM schedules ORDER BY created_at DESC",
            ).fetchall()
        return [self._row_to_schedule(r) for r in rows]

    async def alist_schedules(self) -> list[UserSchedule]:
        return await self._run_sync(self.list_schedules)

    def delete_schedule(self, schedule_id: str) -> bool:
        with self._db_lock:
            conn = self._get_conn()
            cursor = conn.execute(
                "DELETE FROM schedules WHERE id = ?", (schedule_id,),
            )
            conn.commit()
            return cursor.rowcount > 0

    async def adelete_schedule(self, schedule_id: str) -> bool:
        return await self._run_sync(self.delete_schedule, schedule_id)

    def claim_schedule_execution(self, schedule_id: str, now: float, min_gap_s: float) -> bool:
        """Atomically claim a schedule execution to prevent concurrent firing.
        
        Returns True if claimed successfully, False if already claimed recently.
        """
        with self._db_lock:
            conn = self._get_conn()
            cutoff = now - min_gap_s
            cursor = conn.execute(
                "UPDATE schedules SET last_run_at = ?, updated_at = ? "
                "WHERE id = ? AND (last_run_at IS NULL OR last_run_at < ?)",
                (now, now, schedule_id, cutoff),
            )
            conn.commit()
            return cursor.rowcount == 1

    async def aclaim_schedule_execution(self, schedule_id: str, now: float, min_gap_s: float) -> bool:
        return await self._run_sync(self.claim_schedule_execution, schedule_id, now, min_gap_s)

    def disable_schedule(self, schedule_id: str) -> None:
        """Disable a schedule (e.g. after once-only execution)."""
        with self._db_lock:
            conn = self._get_conn()
            conn.execute(
                "UPDATE schedules SET enabled = 0, updated_at = ? WHERE id = ?",
                (time.time(), schedule_id),
            )
            conn.commit()

    async def adisable_schedule(self, schedule_id: str) -> None:
        await self._run_sync(self.disable_schedule, schedule_id)

    def _row_to_schedule(self, row: sqlite3.Row) -> UserSchedule:
        raw_metadata = row["metadata"] if "metadata" in row.keys() else "{}"
        try:
            metadata = json.loads(raw_metadata or "{}")
            if not isinstance(metadata, dict):
                metadata = {}
        except (TypeError, ValueError, json.JSONDecodeError):
            metadata = {}
        return UserSchedule(
            id=row["id"],
            type=row["type"] or "task",
            title=row["title"] or "",
            prompt=row["prompt"] or "",
            time=row["time"] or "09:00",
            date=row["date"] or "",
            repeat=row["repeat"] or "daily",
            schedule_kind=row["schedule_kind"] or "simple",
            cron_expr=row["cron_expr"] or "",
            timezone=row["timezone"] or "",
            interval_s=row["interval_s"] or 0,
            run_at=row["run_at"] or 0,
            next_run_at=row["next_run_at"],
            enabled=bool(row["enabled"]),
            notify_feishu=bool(row["notify_feishu"]),
            last_run_at=row["last_run_at"],
            cascade_id=row["cascade_id"] if "cascade_id" in row.keys() else "",
            max_runs=int(row["max_runs"]) if "max_runs" in row.keys() else 0,
            total_runs=int(row["total_runs"]) if "total_runs" in row.keys() else 0,
            source=row["source"] if "source" in row.keys() and row["source"] else "manual",
            category=row["category"] if "category" in row.keys() else "",
            metadata=metadata,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def update_schedule_next_run_at(
        self, schedule_id: str, next_run_at: float | None,
    ) -> None:
        """Update the cached next_run_at for a schedule."""
        with self._db_lock:
            conn = self._get_conn()
            conn.execute(
                "UPDATE schedules SET next_run_at = ?, updated_at = ? WHERE id = ?",
                (next_run_at, time.time(), schedule_id),
            )
            conn.commit()

    async def aupdate_schedule_next_run_at(
        self, schedule_id: str, next_run_at: float | None,
    ) -> None:
        await self._run_sync(self.update_schedule_next_run_at, schedule_id, next_run_at)

    def increment_schedule_runs(self, schedule_id: str) -> None:
        """Increment the total_runs counter."""
        with self._db_lock:
            conn = self._get_conn()
            conn.execute(
                "UPDATE schedules SET total_runs = total_runs + 1, updated_at = ? WHERE id = ?",
                (time.time(), schedule_id),
            )
            conn.commit()

    async def aincrement_schedule_runs(self, schedule_id: str) -> None:
        await self._run_sync(self.increment_schedule_runs, schedule_id)
