"""
SQLite schema for unified memory storage.

Uses APSW (Another Python SQLite Wrapper) to support loading sqlite-vec
extension on macOS where the standard library sqlite3 module has
enable_load_extension disabled at compile time.

Tables:
  - meta:            key-value store for schema version etc.
  - files:           file-level metadata (path, source, hash, mtime, size)
  - chunks:          text chunks (without embeddings — those live in vec_chunks)
  - chunks_fts:      FTS5 full-text search index
  - embedding_cache: cached embedding vectors to avoid recomputation
  - vec_chunks:      sqlite-vec virtual table for KNN vector search

Storage: .cortex/memory.db
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

# ── Schema version ──
SCHEMA_VERSION = 2  # v2: sqlite-vec, removed chunks.embedding column


class _Row:
    """Minimal Row object that supports both index and key access."""
    __slots__ = ("_data", "_desc")

    def __init__(self, data: tuple, description: tuple | None):
        self._data = data
        self._desc = description

    def __getitem__(self, key):
        if isinstance(key, str):
            if self._desc:
                for i, d in enumerate(self._desc):
                    col_name = d[0] if isinstance(d, tuple) else d
                    if col_name == key:
                        return self._data[i]
            raise KeyError(key)
        return self._data[key]

    def __len__(self):
        return len(self._data)

    def keys(self):
        if self._desc:
            return [d[0] if isinstance(d, tuple) else d for d in self._desc]
        return []


class _CursorWrapper:
    """Wraps an apsw Cursor to mimic sqlite3 Cursor behavior."""

    def __init__(self, cursor, connection):
        self._cursor = cursor
        self._connection = connection
        self._description = None
        self.rowcount = -1

    @property
    def description(self):
        try:
            desc = self._cursor.getdescription()
            return desc
        except Exception:
            return self._description

    def fetchone(self):
        try:
            row = next(self._cursor)
            desc = None
            try:
                desc = self._cursor.getdescription()
            except Exception:
                pass
            return _Row(row, desc)
        except StopIteration:
            return None

    def fetchall(self):
        desc = None
        try:
            desc = self._cursor.getdescription()
        except Exception:
            pass
        results = []
        for row in self._cursor:
            if desc is None:
                try:
                    desc = self._cursor.getdescription()
                except Exception:
                    pass
            results.append(_Row(row, desc))
        return results

    def __iter__(self):
        return self

    def __next__(self):
        try:
            row = next(self._cursor)
            desc = None
            try:
                desc = self._cursor.getdescription()
            except Exception:
                pass
            return _Row(row, desc)
        except StopIteration:
            raise


class ConnectionWrapper:
    """Wraps an apsw Connection to provide sqlite3-compatible interface."""

    def __init__(self, apsw_conn):
        self._conn = apsw_conn
        self.row_factory = None  # Compatibility flag (always behaves like Row)
        self._vec_loaded = False

    def execute(self, sql: str, params=None):
        cursor = self._conn.cursor()
        c = _CursorWrapper(cursor, self)
        if params:
            cursor.execute(sql, params)
        else:
            cursor.execute(sql)
        # Estimate rowcount for DELETE/UPDATE
        if sql.strip().upper().startswith(("DELETE", "UPDATE", "INSERT")):
            c.rowcount = self._conn.changes()
        return c

    def executemany(self, sql: str, params_seq):
        cursor = self._conn.cursor()
        for params in params_seq:
            cursor.execute(sql, params)
        return _CursorWrapper(cursor, self)

    def begin_transaction(self):
        """Begin an explicit transaction."""
        self._conn.cursor().execute("BEGIN")

    def commit(self):
        """Commit the current transaction (no-op if autocommit)."""
        try:
            self._conn.cursor().execute("COMMIT")
        except Exception:
            pass  # apsw autocommit: no active transaction to commit

    def rollback(self):
        """Rollback the current transaction."""
        try:
            self._conn.cursor().execute("ROLLBACK")
        except Exception:
            pass

    def __enter__(self):
        """Context manager: begin transaction."""
        self.begin_transaction()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager: commit on success, rollback on error."""
        if exc_type:
            self.rollback()
        else:
            self.commit()
        return False

    def close(self):
        self._conn.close()

    def load_sqlite_vec(self) -> bool:
        """Load the sqlite-vec extension via apsw."""
        try:
            import sqlite_vec
            self._conn.enableloadextension(True)
            self._conn.loadextension(sqlite_vec.loadable_path())
            self._conn.enableloadextension(False)
            self._vec_loaded = True
            return True
        except (ImportError, OSError, AttributeError) as e:
            logger.warning("sqlite-vec not available: %s", e)
            return False


def open_database(db_path: str) -> ConnectionWrapper:
    """Open SQLite connection with WAL mode and performance pragmas."""
    import apsw

    conn = apsw.Connection(db_path)
    wrapper = ConnectionWrapper(conn)
    wrapper.execute("PRAGMA journal_mode=WAL")
    wrapper.execute("PRAGMA synchronous=NORMAL")
    wrapper.execute("PRAGMA foreign_keys=ON")
    wrapper.execute("PRAGMA busy_timeout=5000")
    return wrapper


def ensure_schema(conn: ConnectionWrapper, dims: int = 1024) -> dict[str, Any]:
    """Create all tables if they don't exist. Returns feature availability."""

    # ── Load sqlite-vec ──
    vec_available = conn.load_sqlite_vec()

    # ── Meta table ──
    conn.execute("""
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    # ── Files table ──
    conn.execute("""
        CREATE TABLE IF NOT EXISTS files (
            path    TEXT PRIMARY KEY,
            source  TEXT NOT NULL DEFAULT 'memory',
            hash    TEXT NOT NULL,
            mtime   REAL NOT NULL,
            size    INTEGER NOT NULL
        )
    """)

    # ── Chunks table (no embedding column — stored in vec_chunks) ──
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chunks (
            id           TEXT PRIMARY KEY,
            path         TEXT NOT NULL,
            source       TEXT NOT NULL DEFAULT 'memory',
            start_line   INTEGER NOT NULL,
            end_line     INTEGER NOT NULL,
            hash         TEXT NOT NULL,
            model        TEXT NOT NULL DEFAULT '',
            text         TEXT NOT NULL,
            tags         TEXT NOT NULL DEFAULT '',
            trigger      TEXT NOT NULL DEFAULT 'model_decision',
            access_count INTEGER NOT NULL DEFAULT 0,
            created_at   REAL NOT NULL,
            updated_at   REAL NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_source ON chunks(source)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_hash ON chunks(hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_trigger ON chunks(trigger)")

    # ── Schema migration: add tags/trigger columns if missing ──
    try:
        existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chunks)").fetchall()}
        if "tags" not in existing_cols:
            conn.execute("ALTER TABLE chunks ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
            logger.info("Migrated: added 'tags' column to chunks")
        if "trigger" not in existing_cols:
            conn.execute("ALTER TABLE chunks ADD COLUMN trigger TEXT NOT NULL DEFAULT 'model_decision'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_trigger ON chunks(trigger)")
            logger.info("Migrated: added 'trigger' column to chunks")
        if "access_count" not in existing_cols:
            conn.execute("ALTER TABLE chunks ADD COLUMN access_count INTEGER NOT NULL DEFAULT 0")
            logger.info("Migrated: added 'access_count' column to chunks")
    except (OSError, ValueError, KeyError) as e:
        logger.warning("Schema migration check failed (non-fatal): %s", e)

    # ── Embedding cache ──
    conn.execute("""
        CREATE TABLE IF NOT EXISTS embedding_cache (
            provider    TEXT NOT NULL,
            model       TEXT NOT NULL,
            hash        TEXT NOT NULL,
            embedding   BLOB NOT NULL,
            dims        INTEGER,
            updated_at  REAL NOT NULL,
            PRIMARY KEY (provider, model, hash)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_cache_updated ON embedding_cache(updated_at)"
    )

    # ── FTS5 full-text search ──
    fts_available = False
    fts_error: str | None = None
    try:
        conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                text,
                id UNINDEXED,
                path UNINDEXED,
                source UNINDEXED,
                start_line UNINDEXED,
                end_line UNINDEXED
            )
        """)
        fts_available = True
    except (OSError, ValueError) as e:
        fts_error = str(e)
        logger.warning("FTS5 not available: %s", fts_error)

    # ── sqlite-vec virtual table ──
    vec_error: str | None = None
    if vec_available:
        try:
            conn.execute(f"""
                CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks
                USING vec0(
                    chunk_id TEXT PRIMARY KEY,
                    embedding float[{dims}]
                )
            """)
        except (OSError, ValueError) as e:
            vec_error = str(e)
            vec_available = False
            logger.warning("Failed to create vec_chunks table: %s", vec_error)

    # ── Store schema version ──
    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('embedding_dims', ?)",
        (str(dims),),
    )

    return {
        "fts_available": fts_available,
        "fts_error": fts_error,
        "vec_available": vec_available,
        "vec_error": vec_error,
    }


def get_schema_version(conn: ConnectionWrapper) -> int:
    """Get current schema version, or 0 if not set."""
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        return int(row["value"]) if row else 0
    except (OSError, ValueError, KeyError):
        return 0


def get_embedding_dims(conn: ConnectionWrapper) -> int:
    """Get stored embedding dimensions, or 1024 as default."""
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'embedding_dims'"
        ).fetchone()
        return int(row["value"]) if row else 1024
    except (OSError, ValueError, KeyError):
        return 1024


def get_file_count(conn: ConnectionWrapper, source: str | None = None) -> int:
    """Count indexed files, optionally filtered by source."""
    if source:
        row = conn.execute(
            "SELECT COUNT(*) as c FROM files WHERE source = ?", (source,)
        ).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) as c FROM files").fetchone()
    return row["c"] if row else 0


def get_chunk_count(conn: ConnectionWrapper, source: str | None = None) -> int:
    """Count indexed chunks, optionally filtered by source."""
    if source:
        row = conn.execute(
            "SELECT COUNT(*) as c FROM chunks WHERE source = ?", (source,)
        ).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) as c FROM chunks").fetchone()
    return row["c"] if row else 0
