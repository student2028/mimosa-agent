"""
Unified Memory Manager — high-level API for memory operations.

SQLite + sqlite-vec backend with proper schema columns for tags/trigger,
FTS5 + vector sync on updates, fuzzy dedup, and bounded queries.
"""

from __future__ import annotations

import asyncio
import difflib
import fnmatch
import glob
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import Counter
from dataclasses import replace
from typing import Any

from cortex.llm.message import ChatMessage, Role
from cortex.memory.core_memory import CoreMemory
from cortex.memory.types import MemoryActionType, MemorySource, MemoryTrigger

logger = logging.getLogger(__name__)


# ── Function result clearing (LLM prompt prep) ──
# Older tool payloads are replaced with a short placeholder so the tool/assistant
# chain stays intact without megabyte-long run_command/view_file dumps.

TOOL_RESULT_CLEAR_KEEP_RECENT = 5
TOOL_RESULT_CLEAR_MAX_CHARS = 1000

_TOOL_RESULT_DISCARDED_TEMPLATE = (
    "[Result discarded to save memory. Original length: {orig_len}. "
    "If you still need this exact detailed output, please run the tool again.]"
)


def _tool_payload_char_len(content: str | list | None) -> int:
    """Character length of tool message content (string or multimodal text parts)."""
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                total += len(part.get("text") or "")
            elif isinstance(part, str):
                total += len(part)
        return total
    return len(str(content))


def compact_tool_results_for_llm(
    messages: list[ChatMessage],
    *,
    keep_recent: int = TOOL_RESULT_CLEAR_KEEP_RECENT,
    max_content_chars: int = TOOL_RESULT_CLEAR_MAX_CHARS,
) -> list[ChatMessage]:
    """
    Clear oversized payloads from *older* tool (function result) messages.

    The newest ``keep_recent`` tool messages are left unchanged. Among earlier
    tool messages, those with content longer than ``max_content_chars`` are
    replaced with a short placeholder; shorter old tool outputs are kept.
    System, user, and assistant messages are never modified.
    """
    if not messages:
        return messages
    if keep_recent < 0:
        return messages

    tool_indices = [i for i, m in enumerate(messages) if m.role == Role.TOOL]
    if len(tool_indices) <= keep_recent:
        return messages

    protected: set[int] = set()
    if keep_recent > 0:
        protected = set(tool_indices[-keep_recent:])

    out = list(messages)
    for i in tool_indices:
        if i in protected:
            continue
        msg = out[i]
        n = _tool_payload_char_len(msg.content)
        if n <= max_content_chars:
            continue
        out[i] = replace(
            msg,
            content=_TOOL_RESULT_DISCARDED_TEMPLATE.format(orig_len=n),
        )
    return out


# ── Memory dataclass ──

class Memory:
    """A single memory entry."""
    __slots__ = (
        "id", "content", "source", "trigger", "glob_pattern",
        "tags", "created_at", "updated_at", "access_count",
        "last_accessed_at", "conversation_id", "metadata",
    )

    def __init__(
        self,
        id: str | None = None,
        content: str = "",
        source: MemorySource = MemorySource.USER,
        trigger: MemoryTrigger = MemoryTrigger.ALWAYS_ON,
        glob_pattern: str | None = None,
        tags: list[str] | None = None,
        created_at: float | None = None,
        updated_at: float | None = None,
        access_count: int = 0,
        last_accessed_at: float = 0.0,
        conversation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        self.id = id or uuid.uuid4().hex[:16]
        self.content = content
        self.source = source
        self.trigger = trigger
        self.glob_pattern = glob_pattern
        self.tags = tags or []
        self.created_at = created_at or time.time()
        self.updated_at = updated_at or time.time()
        self.access_count = access_count
        self.last_accessed_at = last_accessed_at
        self.conversation_id = conversation_id
        self.metadata = metadata or {}

    def to_dict(self) -> dict:
        return {
            "id": self.id, "content": self.content,
            "source": self.source.value, "trigger": self.trigger.value,
            "glob_pattern": self.glob_pattern, "tags": self.tags,
            "created_at": self.created_at, "updated_at": self.updated_at,
            "access_count": self.access_count,
            "last_accessed_at": self.last_accessed_at,
            "conversation_id": self.conversation_id,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Memory:
        return cls(
            id=data.get("id"),
            content=data.get("content", ""),
            source=MemorySource(data.get("source", "user")),
            trigger=MemoryTrigger(data.get("trigger", "always_on")),
            glob_pattern=data.get("glob_pattern"),
            tags=data.get("tags", []),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
            access_count=data.get("access_count", 0),
            last_accessed_at=data.get("last_accessed_at", 0.0),
            conversation_id=data.get("conversation_id"),
            metadata=data.get("metadata", {}),
        )


class MemoryManager:
    """
    Unified Memory Manager — SQLite + sqlite-vec backend.

    Drop-in replacement for the old MemoryManager with proper schema:
    - tags/trigger stored in dedicated indexed columns
    - FTS5 + vec sync on every mutation
    - fuzzy dedup via SequenceMatcher
    - bounded queries with LIMIT
    """

    def __init__(
        self,
        db_path: str | None = None,
        core_memory: CoreMemory | None = None,
        max_memories: int = 100,
        embedding_provider: Any | None = None,
    ) -> None:
        self._db_path = db_path
        self._core_memory = core_memory
        self._max_memories = max_memories
        self._embedding = embedding_provider
        self._conn = None
        self._features: dict[str, Any] = {}
        self._mgr_lock = threading.Lock()
        self._digest_cache: dict[tuple[Any, ...], str] = {}
        self._action_log: list[dict[str, Any]] = []
        self._audit_dir: str | None = None

        if db_path:
            self._init_db()

    def _init_db(self) -> None:
        """Initialize SQLite database and schema."""
        from cortex.memory.schema import open_database, ensure_schema

        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        self._conn = open_database(self._db_path)

        dims = 1024
        if self._embedding:
            dims = self._embedding.dims
        else:
            dims = int(os.environ.get("EMBEDDING_DIMS", "1024"))

        self._features = ensure_schema(self._conn, dims=dims)

        self._audit_dir = os.path.join(os.path.dirname(self._db_path), "audit")
        os.makedirs(self._audit_dir, exist_ok=True)

        logger.info(
            "UnifiedMemoryManager: db=%s, vec=%s, fts=%s",
            self._db_path,
            self._features.get("vec_available"),
            self._features.get("fts_available"),
        )

    @property
    def core_memory(self) -> CoreMemory | None:
        return self._core_memory

    @property
    def conn(self) -> Any:
        return self._conn

    # ═══════════════════════════════════════════
    #  CRUD
    # ═══════════════════════════════════════════

    def create_memory(
        self,
        content: str,
        source: MemorySource = MemorySource.USER,
        trigger: MemoryTrigger = MemoryTrigger.MODEL_DECISION,
        glob_pattern: str | None = None,
        tags: list[str] | None = None,
        conversation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Memory:
        """Create and store a new memory. Embedding computed OUTSIDE lock."""
        normalized = content.strip()
        clean_tags = self._normalize_tags(tags or [])
        now = time.time()

        # ── Pre-compute embedding OUTSIDE lock (network I/O) ──
        pre_vec: list[float] | None = None
        if self._embedding and self._features.get("vec_available"):
            try:
                pre_vec = self._embedding.embed_text(normalized)
            except (OSError, ValueError, RuntimeError) as e:
                logger.warning("Pre-embed failed: %s", e)

        # ── Lock only for DB operations ──
        with self._mgr_lock:
            # 1. Fast text dedup
            existing = self._find_duplicate(
                normalized,
                conversation_id=conversation_id,
            )
            if existing:
                self._merge_duplicate_memory(
                    existing,
                    source=source,
                    trigger=trigger,
                    glob_pattern=glob_pattern,
                    tags=clean_tags,
                    conversation_id=conversation_id,
                    metadata=metadata or {},
                )
                existing.updated_at = now
                self._sync_chunk(existing, content_changed=False)
                return existing

            # 2. Profile slot replacement (e.g. language preference changes)
            slot = self._profile_slot(normalized, clean_tags)
            if trigger == MemoryTrigger.ALWAYS_ON and slot:
                slot_memories = self._find_profile_slot_memories(
                    slot,
                    conversation_id=conversation_id,
                )
                if slot_memories:
                    primary = slot_memories[0]
                    old_content = primary.content
                    primary.content = normalized
                    primary.tags = sorted(set(clean_tags) | set(primary.tags))
                    if self._trigger_rank(trigger) > self._trigger_rank(primary.trigger):
                        primary.trigger = trigger
                    if not primary.conversation_id and conversation_id:
                        primary.conversation_id = conversation_id
                    merged_meta = dict(primary.metadata)
                    merged_meta.update(metadata or {})
                    primary.metadata = merged_meta
                    if primary.source == MemorySource.UNSPECIFIED:
                        primary.source = source
                    primary.updated_at = now
                    self._sync_chunk(
                        primary,
                        content_changed=(old_content != normalized),
                        pre_computed_vec=pre_vec,
                    )
                    for extra in slot_memories[1:]:
                        if extra.id != primary.id:
                            self.delete_memory(extra.id)
                    return primary

            # 3. Semantic dedup via vector (if available)
            if pre_vec:
                vec_dup = self._find_vector_duplicate(
                    pre_vec,
                    conversation_id=conversation_id,
                    threshold=0.92,
                )
                if vec_dup:
                    self._merge_duplicate_memory(
                        vec_dup,
                        source=source,
                        trigger=trigger,
                        glob_pattern=glob_pattern,
                        tags=clean_tags,
                        conversation_id=conversation_id,
                        metadata=metadata or {},
                    )
                    vec_dup.updated_at = now
                    self._sync_chunk(vec_dup, content_changed=False)
                    return vec_dup

            memory = Memory(
                content=normalized,
                source=source,
                trigger=trigger,
                glob_pattern=glob_pattern,
                tags=clean_tags,
                conversation_id=conversation_id,
                metadata=metadata or {},
            )
            self._insert_chunk(memory, pre_computed_vec=pre_vec)
            self._log_action(MemoryActionType.CREATE, memory)
            return memory

    def get_memory(self, memory_id: str) -> Memory | None:
        """Get a single memory by ID."""
        if not self._conn:
            return None
        row = self._conn.execute(
            "SELECT * FROM chunks WHERE id = ?", (memory_id,)
        ).fetchone()
        return self._row_to_memory(row) if row else None

    def record_behavior_observation(
        self,
        content: str,
        *,
        tags: list[str] | None = None,
        promote_after: int = 2,
    ) -> Memory:
        """Track repeated workflow habits and promote them once evidence accumulates."""
        required_observations = self._behavior_promote_after(tags or [], promote_after)
        return self._record_observation_memory(
            content,
            tags=tags,
            promote_after=required_observations,
            count_key="behavior_observations",
            kind_key="behavior_kind",
            kind_value="workflow_habit",
        )

    def record_question_observation(
        self,
        content: str,
        *,
        tags: list[str] | None = None,
        promote_after: int = 2,
    ) -> Memory:
        """Track repeated user question themes and motivations."""
        return self._record_observation_memory(
            content,
            tags=tags,
            promote_after=max(1, promote_after),
            count_key="question_observations",
            kind_key="question_kind",
            kind_value="user_focus",
        )

    def _record_observation_memory(
        self,
        content: str,
        *,
        tags: list[str] | None,
        promote_after: int,
        count_key: str,
        kind_key: str,
        kind_value: str,
    ) -> Memory:
        normalized = content.strip()
        clean_tags = self._normalize_tags(tags or [])
        now = time.time()

        with self._mgr_lock:
            existing = self._find_duplicate(normalized, conversation_id=None)
            if existing:
                metadata = dict(existing.metadata)
                count = int(metadata.get(count_key, 1)) + 1
                metadata[count_key] = count
                metadata.setdefault(kind_key, kind_value)
                existing.metadata = metadata
                existing.tags = sorted(set(existing.tags) | set(clean_tags))
                target_trigger = (
                    MemoryTrigger.ALWAYS_ON
                    if count >= promote_after
                    else MemoryTrigger.MODEL_DECISION
                )
                if self._trigger_rank(target_trigger) > self._trigger_rank(existing.trigger):
                    existing.trigger = target_trigger
                if existing.source == MemorySource.UNSPECIFIED:
                    existing.source = MemorySource.CASCADE
                existing.updated_at = now
                self._sync_chunk(existing, content_changed=False)
                return existing

            trigger = (
                MemoryTrigger.ALWAYS_ON
                if promote_after <= 1
                else MemoryTrigger.MODEL_DECISION
            )
            memory = Memory(
                content=normalized,
                source=MemorySource.CASCADE,
                trigger=trigger,
                tags=clean_tags,
                metadata={
                    count_key: 1,
                    kind_key: kind_value,
                },
            )
            self._insert_chunk(memory)
            self._log_action(MemoryActionType.CREATE, memory)
            return memory

    @staticmethod
    def _behavior_promote_after(tags: list[str], default_promote_after: int) -> int:
        tag_set = {tag.lower() for tag in tags}
        if "multi_step" in tag_set:
            return max(3, default_promote_after)
        return max(1, default_promote_after)

    def update_memory(self, memory_id: str, content: str | None = None,
                      tags: list[str] | None = None) -> Memory | None:
        """Update a memory's content and/or tags. Only re-embeds if content changed."""
        if not self._conn:
            return None

        # ── Pre-compute embedding OUTSIDE lock if content changed ──
        mem_before = self.get_memory(memory_id)
        if not mem_before:
            return None

        content_changed = False
        new_content = content.strip() if content is not None else mem_before.content
        if tags is not None and set(tags) != set(mem_before.tags):
            # We don't change content_changed for tags, just to know if we need a DB write
            pass

        if new_content != mem_before.content:
            content_changed = True

        pre_vec: list[float] | None = None
        if content_changed and self._embedding and self._features.get("vec_available"):
            try:
                pre_vec = self._embedding.embed_text(new_content)
            except (OSError, ValueError, RuntimeError) as e:
                logger.warning("Pre-embed failed during update: %s", e)

        # ── Lock only for DB operations ──
        with self._mgr_lock:
            # Re-fetch to avert race conditions
            mem = self.get_memory(memory_id)
            if not mem:
                return None
            if content is not None:
                mem.content = new_content
            if tags is not None:
                mem.tags = self._normalize_tags(tags)
            mem.updated_at = time.time()
            self._sync_chunk(mem, content_changed=content_changed, pre_computed_vec=pre_vec)
            self._log_action(MemoryActionType.UPDATE, mem)
            return mem

    def delete_memory(self, memory_id: str) -> bool:
        """Delete a memory and clean up FTS + vec."""
        if not self._conn:
            return False
        with self._mgr_lock:
            row = self._conn.execute(
                "SELECT id FROM chunks WHERE id = ?", (memory_id,)
            ).fetchone()
            if not row:
                return False

            self._conn.execute("DELETE FROM chunks WHERE id = ?", (memory_id,))
            # FTS cleanup
            try:
                self._conn.execute(
                    "DELETE FROM chunks_fts WHERE id = ?", (memory_id,)
                )
            except (OSError, ValueError) as e:
                logger.debug("FTS delete skipped for %s: %s", memory_id, e)
            # Vec cleanup
            if self._features.get("vec_available"):
                try:
                    from cortex.memory.vectorstore import delete_vector
                    delete_vector(self._conn, memory_id)
                except (OSError, ValueError) as e:
                    logger.debug("Vec delete skipped for %s: %s", memory_id, e)
            self._invalidate_digest_cache()
            return True

    def get_all_memories(self, limit: int = 200) -> list[Memory]:
        """List memories, newest first, with upper bound."""
        if not self._conn:
            return []
        rows = self._conn.execute(
            "SELECT * FROM chunks ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._row_to_memory(r) for r in rows]

    def search_memories(
        self,
        query: str,
        active_files: list[str] | None = None,
        conversation_id: str | None = None,
        limit: int = 10,
        include_manual: bool = True,
    ) -> list[Memory]:
        """Hybrid search: vector + FTS5 keyword → LIKE fallback."""
        if not self._conn:
            return []
        fetch_limit = max(limit * 5, limit)

        # Try hybrid (vector + FTS)
        if self._embedding and self._features.get("vec_available"):
            try:
                from cortex.memory.hybrid_search import (
                    search_vector, search_keyword, merge_hybrid_results,
                    apply_temporal_decay,
                )
                query_vec = self._embedding.embed_text(query)
                vec_results = search_vector(self._conn, query_vec, limit=fetch_limit)
                kw_results = search_keyword(self._conn, query, limit=fetch_limit)
                merged = merge_hybrid_results(
                    vector_results=vec_results,
                    keyword_results=kw_results,
                    apply_mmr=True,
                )
                merged = apply_temporal_decay(merged, self._conn)
                results = []
                chunk_ids = [sr.chunk_id for sr in merged[:fetch_limit]]
                if chunk_ids:
                    results = self._batch_get_memories(chunk_ids)
                scoped = self._filter_memories_for_scope(
                    results,
                    active_files=active_files,
                    conversation_id=conversation_id,
                    include_manual=include_manual,
                    limit=None,
                )
                if scoped:
                    return self._rerank_search_results(scoped, query=query, limit=limit)
            except Exception as e:
                logger.warning("Hybrid search failed, falling back: %s", e)

        # Fallback: FTS5
        if self._features.get("fts_available"):
            try:
                from cortex.memory.hybrid_search import search_keyword
                kw_results = search_keyword(self._conn, query, limit=fetch_limit)
                results = []
                chunk_ids = [sr.chunk_id for sr in kw_results[:fetch_limit]]
                if chunk_ids:
                    results = self._batch_get_memories(chunk_ids)
                scoped = self._filter_memories_for_scope(
                    results,
                    active_files=active_files,
                    conversation_id=conversation_id,
                    include_manual=include_manual,
                    limit=None,
                )
                if scoped:
                    return self._rerank_search_results(scoped, query=query, limit=limit)
            except Exception:
                pass

        # Final fallback: LIKE
        q = f"%{query}%"
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE text LIKE ? ORDER BY updated_at DESC",
            (q,),
        ).fetchall()
        scoped = self._filter_memories_for_scope(
            [self._row_to_memory(r) for r in rows],
            active_files=active_files,
            conversation_id=conversation_id,
            include_manual=include_manual,
            limit=None,
        )
        return self._rerank_search_results(scoped, query=query, limit=limit)

    def get_activated_memories(
        self,
        active_files: list[str] | None = None,
        conversation_id: str | None = None,
        limit: int = 8,
        record_access: bool = False,
        query: str | None = None,
    ) -> list[Memory]:
        """Get always-on memories via indexed trigger column."""
        if not self._conn:
            return []
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE trigger IN ('always_on', 'glob') "
            "ORDER BY updated_at DESC",
        ).fetchall()
        memories = self._filter_memories_for_scope(
            [self._row_to_memory(r) for r in rows],
            active_files=active_files,
            conversation_id=conversation_id,
            include_manual=True,
            auto_only=True,
            limit=None,
        )
        if query:
            memories = [
                memory for memory in memories
                if self._matches_activation_query(memory, query)
                and self._matches_behavior_activation_query(memory, query)
                and self._matches_auto_generated_activation_query(memory, query)
            ]
        memories.sort(key=self._activated_memory_sort_key, reverse=True)
        if limit > 0:
            memories = memories[:limit]
        if record_access and memories:
            ids = [m.id for m in memories]
            placeholders = ",".join("?" * len(ids))
            try:
                self._conn.execute(
                    f"UPDATE chunks SET access_count = access_count + 1 WHERE id IN ({placeholders})",
                    ids,
                )
            except OSError:
                pass
        return memories

    # ═══════════════════════════════════════════
    #  Import
    # ═══════════════════════════════════════════

    def import_file(
        self, file_path: str, tags: list[str] | None = None, source: str = "import"
    ) -> dict[str, Any]:
        """Import a markdown/text file as memory chunks."""
        if not self._conn:
            return {"error": "Database not initialized"}
        if not os.path.isfile(file_path):
            return {"error": f"File not found: {file_path}"}
        if os.path.getsize(file_path) > 20 * 1024 * 1024:
            return {"error": "File too large (>20MB)"}

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()
        except (OSError, UnicodeDecodeError) as e:
            return {"error": f"Read failed: {e}"}
        if not content.strip():
            return {"error": "File is empty"}

        from cortex.memory.chunker import chunk_markdown

        file_hash = hashlib.sha256(content.encode()).hexdigest()
        now = time.time()
        tags_str = ",".join(self._normalize_tags(tags or []))

        # Register file
        with self._conn:  # BEGIN TRANSACTION
            self._conn.execute(
                "INSERT OR REPLACE INTO files (path, source, hash, mtime, size) VALUES (?, ?, ?, ?, ?)",
                (file_path, source, file_hash, now, len(content)),
            )

            # Clean old chunks/FTS for this file before re-import
            old_ids = [r["id"] for r in self._conn.execute(
                "SELECT id FROM chunks WHERE path = ?", (file_path,)
            ).fetchall()]
            if old_ids:
                placeholders = ",".join("?" * len(old_ids))
                self._conn.execute(f"DELETE FROM chunks WHERE id IN ({placeholders})", old_ids)
                try:
                    self._conn.execute(f"DELETE FROM chunks_fts WHERE id IN ({placeholders})", old_ids)
                except (OSError, ValueError):
                    pass
                if self._features.get("vec_available"):
                    try:
                        from cortex.memory.vectorstore import delete_vector
                        for oid in old_ids:
                            delete_vector(self._conn, oid)
                    except (OSError, ValueError):
                        pass

            # Chunk and store
            chunks = chunk_markdown(content)
            chunk_ids = []
            for chunk in chunks:
                chunk_id = f"{os.path.basename(file_path)}_{chunk.start_line}_{chunk.hash[:8]}"
                self._conn.execute(
                    """INSERT OR REPLACE INTO chunks
                       (id, path, source, start_line, end_line, hash, model, text,
                        tags, trigger, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (chunk_id, file_path, source, chunk.start_line, chunk.end_line,
                     chunk.hash, "", chunk.text, tags_str, "model_decision", now, now),
                )
                try:
                    self._conn.execute(
                        "INSERT INTO chunks_fts (text, id, path, source, start_line, end_line) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (chunk.text, chunk_id, file_path, source, chunk.start_line, chunk.end_line),
                    )
                except (OSError, ValueError) as e:
                    logger.warning("FTS insert failed for chunk %s: %s", chunk_id, e)
                chunk_ids.append((chunk_id, chunk.text))
        # END TRANSACTION

        # Embed
        if self._embedding and self._features.get("vec_available"):
            try:
                from cortex.memory.vectorstore import upsert_vectors_batch
                texts = [text for _, text in chunk_ids]
                embeddings = self._embedding.embed_batch(texts)
                items = [(cid, emb) for (cid, _), emb in zip(chunk_ids, embeddings)]
                upsert_vectors_batch(self._conn, items)
            except (OSError, ValueError, RuntimeError) as e:
                logger.warning("Embedding failed for %s: %s", file_path, e)

        self._invalidate_digest_cache()
        return {"path": file_path, "chunks": len(chunk_ids), "total_chars": len(content)}

    def list_files(self) -> list[dict[str, Any]]:
        """List all imported files with chunk counts."""
        if not self._conn:
            return []
        rows = self._conn.execute(
            "SELECT f.path, f.source, f.hash, f.mtime, f.size, "
            "       (SELECT COUNT(*) FROM chunks c WHERE c.path = f.path) as chunk_count "
            "FROM files f ORDER BY f.mtime DESC"
        ).fetchall()
        return [
            {
                "path": r["path"],
                "name": os.path.basename(r["path"]),
                "source": r["source"],
                "hash": r["hash"],
                "imported_at": r["mtime"],
                "size": r["size"],
                "chunk_count": r["chunk_count"],
            }
            for r in rows
        ]

    def delete_file(self, file_path: str) -> dict[str, Any]:
        """Delete an imported file and ALL its associated chunks/FTS/vec."""
        if not self._conn:
            return {"error": "Database not initialized"}
        # Get all chunk IDs for this file
        chunk_rows = self._conn.execute(
            "SELECT id FROM chunks WHERE path = ?", (file_path,)
        ).fetchall()
        chunk_ids = [r["id"] for r in chunk_rows]

        if not chunk_ids:
            # Still try to delete from files table
            self._conn.execute("DELETE FROM files WHERE path = ?", (file_path,))
            return {"deleted_file": file_path, "deleted_chunks": 0}

        placeholders = ",".join("?" * len(chunk_ids))
        # Delete chunks
        self._conn.execute(f"DELETE FROM chunks WHERE id IN ({placeholders})", chunk_ids)
        # Delete FTS
        try:
            self._conn.execute(f"DELETE FROM chunks_fts WHERE id IN ({placeholders})", chunk_ids)
        except (OSError, ValueError):
            pass
        # Delete vectors
        if self._features.get("vec_available"):
            try:
                from cortex.memory.vectorstore import delete_vectors_batch
                delete_vectors_batch(self._conn, chunk_ids)
            except (OSError, ValueError):
                pass
        # Delete file record
        self._conn.execute("DELETE FROM files WHERE path = ?", (file_path,))
        self._invalidate_digest_cache()
        return {"deleted_file": file_path, "deleted_chunks": len(chunk_ids)}

    def import_directory(
        self, dir_path: str, pattern: str = "*.md",
        tags: list[str] | None = None, recursive: bool = False,
    ) -> dict[str, Any]:
        """Batch import files from a directory."""
        if not os.path.isdir(dir_path):
            return {"error": f"Directory not found: {dir_path}"}
        if recursive:
            files = sorted(glob.glob(os.path.join(dir_path, "**", pattern), recursive=True))
        else:
            files = sorted(glob.glob(os.path.join(dir_path, pattern)))
        if not files:
            return {"error": f"No files matching '{pattern}'"}

        results = {"success": 0, "failed": 0, "details": []}
        for fp in files:
            if not os.path.isfile(fp):
                continue
            r = self.import_file(fp, tags=tags)
            if "error" in r:
                results["failed"] += 1
                results["details"].append(f"✗ {os.path.basename(fp)}: {r['error']}")
            else:
                results["success"] += 1
                results["details"].append(f"✓ {os.path.basename(fp)}: {r['chunks']} chunks")
        return results

    # ═══════════════════════════════════════════
    #  Prompt Injection
    # ═══════════════════════════════════════════

    def inject_into_prompt(
        self,
        messages: list[ChatMessage],
        active_files: list[str] | None = None,
        conversation_id: str | None = None,
        active_limit: int = 6,
        retrieval_query: str | None = None,
        retrieved_limit: int = 3,
    ) -> list[ChatMessage]:
        """Inject core memory + activated memories + digest into prompt."""
        sections: list[str] = []

        if self._core_memory:
            rendered = self._core_memory.render()
            if rendered:
                sections.append(rendered)

        active_memories = self.get_activated_memories(
            active_files=active_files,
            conversation_id=conversation_id,
            limit=active_limit,
            record_access=True,
            query=retrieval_query,
        )
        if active_memories:
            rendered = [f"- {mem.content}" for mem in active_memories]
            sections.append(
                "<activated_memories>\n"
                + "\n".join(rendered)
                + "\n</activated_memories>"
            )

        retrieved_memories = self._get_prompt_retrieved_memories(
            query=retrieval_query,
            active_files=active_files,
            conversation_id=conversation_id,
            limit=retrieved_limit,
            exclude_ids={mem.id for mem in active_memories},
        )
        if retrieved_memories:
            rendered = [f"- {mem.content}" for mem in retrieved_memories]
            sections.append(
                "<retrieved_memories>\n"
                + "\n".join(rendered)
                + "\n</retrieved_memories>"
            )

        digest = self.build_memory_digest(conversation_id=conversation_id)
        if digest:
            sections.append(f"<archival_digest>\n{digest}\n</archival_digest>")

        if not sections:
            return messages

        injection = "\n\n".join(sections)
        result = messages.copy()
        # Merge into existing system message instead of inserting a new one
        # (some providers like SiliconFlow reject multiple/non-contiguous system messages)
        for i, msg in enumerate(result):
            if msg.role.value == "system":
                if isinstance(msg.content, list):
                    merged = list(msg.content)
                    merged.append({"type": "text", "text": injection})
                    result[i] = ChatMessage.system(merged)
                else:
                    result[i] = ChatMessage.system(
                        (msg.content or "") + "\n\n" + injection
                    )
                return result
        # No system message found — prepend one
        result.insert(0, ChatMessage.system(injection))
        return result

    def build_memory_digest(
        self,
        active_files: list[str] | None = None,
        conversation_id: str | None = None,
    ) -> str:
        """Build a rich digest with topic stats for prompt injection."""
        if not self._conn:
            return ""

        cache_key = (tuple(sorted(active_files or [])), conversation_id)
        if cache_key in self._digest_cache:
            return self._digest_cache[cache_key]

        from cortex.memory.schema import get_chunk_count, get_file_count
        chunk_count = get_chunk_count(self._conn)
        file_count = get_file_count(self._conn)

        if chunk_count == 0:
            self._digest_cache[cache_key] = ""
            return ""

        # Build topic distribution from tags
        tag_counts: Counter[str] = Counter()
        rows = self._conn.execute(
            "SELECT tags FROM chunks WHERE tags != '' LIMIT 500"
        ).fetchall()
        for row in rows:
            for tag in row["tags"].split(","):
                tag = tag.strip()
                if tag:
                    tag_counts[tag] += 1

        topics = ""
        if tag_counts:
            top_tags = " | ".join(
                f"{tag} ({c})" for tag, c in tag_counts.most_common(10)
            )
            topics = f"\n  主题分布：{top_tags}"

        digest = (
            f"[MEMORY DIGEST] 统一记忆库包含 {chunk_count} 条记忆片段"
            f"（来自 {file_count} 个文件）。{topics}\n"
            f"⚠️ 重要：记忆中存储了用户验证过的最佳方案和优化流程。"
            f"在执行任何多步任务前，你必须先调用 memory_search 搜索相关记忆，"
            f"找到最佳方案后直接采用，避免重复走弯路。"
        )
        self._digest_cache[cache_key] = digest
        return digest

    # ═══════════════════════════════════════════
    #  Auto-summarize (engine.py compatibility)
    # ═══════════════════════════════════════════

    def auto_summarize_conversation(
        self,
        conversation_text: str,
        llm_client: Any,
        model: str = "",
        conversation_id: str | None = None,
        *,
        min_length: int = 160,
        max_input_chars: int = 6000,
        max_items: int = 3,
    ) -> list[Memory]:
        """Extract and store memories from conversation text using LLM."""
        if len(conversation_text) < min_length:
            return []

        if len(conversation_text) > max_input_chars:
            truncated = conversation_text[-max_input_chars:]
            if "\n" in truncated:
                truncated = truncated.split("\n", 1)[-1]
            conversation_text = "...(earlier omitted)...\n\n" + truncated

        prompt = _AUTO_SUMMARIZE_PROMPT.format(
            conversation=conversation_text,
            max_items=max_items,
        )

        try:
            result = llm_client.request_chat_completion(
                messages=[ChatMessage.system(prompt)],
                model=model,
                temperature=0.0,
            )
            if result and result.message:
                result = result.message
            if not result or not result.content:
                return []

            content = result.content.strip()
            if "```json" in content:
                content = content.split("```json", 1)[-1].rsplit("```", 1)[0].strip()
            elif content.startswith("```"):
                content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()

            parsed = json.loads(content)
            if not isinstance(parsed, list) or not parsed:
                return []

            created: list[Memory] = []
            for item in parsed[:max_items]:
                if not isinstance(item, dict) or not item.get("content"):
                    continue
                c = str(item["content"]).strip()
                if len(c) < 12 or len(c) > 280:
                    continue
                t = self._normalize_tags(item.get("tags", []))
                if not t:
                    continue
                trigger = self._auto_memory_trigger(c, t)
                scoped_conversation_id = self._auto_memory_conversation_scope(
                    content=c,
                    tags=t,
                    trigger=trigger,
                    conversation_text=conversation_text,
                    conversation_id=conversation_id,
                )
                memory = self.create_memory(
                    content=c,
                    source=MemorySource.CASCADE,
                    trigger=trigger,
                    tags=t,
                    conversation_id=scoped_conversation_id,
                )
                created.append(memory)
            return created
        except (json.JSONDecodeError, ValueError, KeyError) as e:
            logger.warning("Auto-summarize failed: %s", e)
            return []

    async def auto_summarize_conversation_async(
        self, conversation_text: str, llm_client: Any, model: str = "",
        conversation_id: str | None = None,
        *, min_length: int = 160, max_input_chars: int = 6000, max_items: int = 3,
    ) -> list[Memory]:
        """Async variant."""
        return await asyncio.to_thread(
            self.auto_summarize_conversation,
            conversation_text, llm_client, model, conversation_id,
            min_length=min_length, max_input_chars=max_input_chars,
            max_items=max_items,
        )




    # ═══════════════════════════════════════════
    #  Persistence & Maintenance
    # ═══════════════════════════════════════════

    def save(self) -> None:
        """Save core memory (SQLite auto-commits)."""
        if self._core_memory:
            self._core_memory.save()

    def prune(self, max_count: int | None = None) -> int:
        """Prune least-accessed auto-generated memories (LFU policy)."""
        if not self._conn:
            return 0
        limit = max_count or self._max_memories
        row = self._conn.execute(
            "SELECT COUNT(*) as c FROM chunks WHERE source IN ('memory', 'cascade')"
        ).fetchone()
        count = int(row["c"]) if row else 0
        if count <= limit:
            return 0
        excess = count - limit
        # LFU: evict least accessed first, then oldest within ties
        rows = self._conn.execute(
            "SELECT id FROM chunks WHERE source IN ('memory', 'cascade') "
            "ORDER BY access_count ASC, updated_at ASC LIMIT ?",
            (excess,),
        ).fetchall()
        deleted = 0
        for row in rows:
            if self.delete_memory(row["id"]):
                deleted += 1
        return deleted

    def status(self) -> dict[str, Any]:
        """Return memory system status."""
        info = {
            "db_path": self._db_path,
            "vec_available": self._features.get("vec_available", False),
            "fts_available": self._features.get("fts_available", False),
            "core_memory": bool(self._core_memory),
        }
        if self._conn:
            from cortex.memory.schema import get_chunk_count, get_file_count
            info["chunk_count"] = get_chunk_count(self._conn)
            info["file_count"] = get_file_count(self._conn)
        if self._embedding:
            info["embedding"] = self._embedding.status()
        return info

    # ═══════════════════════════════════════════
    #  Internal Helpers
    # ═══════════════════════════════════════════

    def _insert_chunk(self, memory: Memory, *, pre_computed_vec: list[float] | None = None) -> None:
        """Insert a memory into chunks + FTS + vec (all synced)."""
        if not self._conn:
            return

        tags_str = ",".join(memory.tags)
        meta_json = json.dumps({
            "glob_pattern": memory.glob_pattern,
            "conversation_id": memory.conversation_id,
            "metadata": memory.metadata,
        }, ensure_ascii=False)

        self._conn.execute(
            """INSERT OR REPLACE INTO chunks
               (id, path, source, start_line, end_line, hash, model, text,
                tags, trigger, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                memory.id,
                memory.conversation_id or "memory",
                memory.source.value,
                0, 0,
                hashlib.sha256(memory.content.encode()).hexdigest()[:16],
                meta_json,
                memory.content,
                tags_str,
                memory.trigger.value,
                memory.created_at,
                memory.updated_at,
            ),
        )
        # FTS
        try:
            self._conn.execute(
                "INSERT INTO chunks_fts (text, id, path, source, start_line, end_line) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (memory.content, memory.id, memory.conversation_id or "memory",
                 memory.source.value, 0, 0),
            )
        except (OSError, ValueError) as e:
            logger.warning("FTS insert failed for %s: %s", memory.id, e)
        # Vec: use pre-computed embedding if available
        if self._features.get("vec_available"):
            vec = pre_computed_vec
            if vec is None and self._embedding:
                try:
                    vec = self._embedding.embed_text(memory.content)
                except (OSError, ValueError, RuntimeError) as e:
                    logger.warning("Embed failed for %s: %s", memory.id, e)
            if vec:
                try:
                    from cortex.memory.vectorstore import upsert_vector
                    upsert_vector(self._conn, memory.id, vec)
                except (OSError, ValueError) as e:
                    logger.warning("Vec insert failed for %s: %s", memory.id, e)

        self._invalidate_digest_cache()

    def _sync_chunk(self, memory: Memory, *, content_changed: bool = True, pre_computed_vec: list[float] | None = None) -> None:
        """Update chunks table + FTS + vec. Skips re-embed if content unchanged."""
        if not self._conn:
            return
        tags_str = ",".join(memory.tags)
        meta_json = json.dumps({
            "glob_pattern": memory.glob_pattern,
            "conversation_id": memory.conversation_id,
            "metadata": memory.metadata,
        }, ensure_ascii=False)

        self._conn.execute(
            "UPDATE chunks SET text=?, model=?, tags=?, trigger=?, updated_at=? WHERE id=?",
            (memory.content, meta_json, tags_str, memory.trigger.value,
             memory.updated_at, memory.id),
        )

        # Sync FTS only if content changed
        if content_changed:
            try:
                self._conn.execute("DELETE FROM chunks_fts WHERE id = ?", (memory.id,))
                self._conn.execute(
                    "INSERT INTO chunks_fts (text, id, path, source, start_line, end_line) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (memory.content, memory.id, memory.conversation_id or "memory",
                     memory.source.value, 0, 0),
                )
            except (OSError, ValueError) as e:
                logger.warning("FTS sync failed for %s: %s", memory.id, e)

        # Re-embed only if content changed
        if content_changed and self._features.get("vec_available"):
            vec = pre_computed_vec
            if vec is None and self._embedding:
                try:
                    vec = self._embedding.embed_text(memory.content)
                except (OSError, ValueError, RuntimeError) as e:
                    logger.warning("Embed sync failed for %s: %s", memory.id, e)
            if vec:
                try:
                    from cortex.memory.vectorstore import upsert_vector
                    upsert_vector(self._conn, memory.id, vec)
                except (OSError, ValueError) as e:
                    logger.warning("Vec sync failed for %s: %s", memory.id, e)

        self._invalidate_digest_cache()

    @staticmethod
    def _trigger_rank(trigger: MemoryTrigger) -> int:
        order = {
            MemoryTrigger.UNSPECIFIED: 0,
            MemoryTrigger.MANUAL: 1,
            MemoryTrigger.MODEL_DECISION: 2,
            MemoryTrigger.GLOB: 3,
            MemoryTrigger.ALWAYS_ON: 4,
        }
        return order.get(trigger, 0)

    def _merge_duplicate_memory(
        self,
        memory: Memory,
        *,
        source: MemorySource,
        trigger: MemoryTrigger,
        glob_pattern: str | None,
        tags: list[str],
        conversation_id: str | None,
        metadata: dict[str, Any],
    ) -> None:
        memory.tags = sorted(set(memory.tags) | set(tags))
        if self._trigger_rank(trigger) > self._trigger_rank(memory.trigger):
            memory.trigger = trigger
        if trigger == MemoryTrigger.GLOB and glob_pattern:
            memory.glob_pattern = glob_pattern
        if not memory.glob_pattern and glob_pattern:
            memory.glob_pattern = glob_pattern
        if not memory.conversation_id and conversation_id:
            memory.conversation_id = conversation_id
        merged_meta = dict(memory.metadata)
        merged_meta.update(metadata)
        memory.metadata = merged_meta
        if memory.source == MemorySource.UNSPECIFIED:
            memory.source = source

    @staticmethod
    def _is_same_scope(
        memory: Memory,
        conversation_id: str | None,
    ) -> bool:
        return (memory.conversation_id or None) == (conversation_id or None)

    @staticmethod
    def _matches_active_files(
        memory: Memory,
        active_files: list[str] | None,
    ) -> bool:
        if memory.trigger != MemoryTrigger.GLOB:
            return True
        if not active_files or not memory.glob_pattern:
            return False
        for path in active_files:
            base = os.path.basename(path)
            if fnmatch.fnmatch(path, memory.glob_pattern) or fnmatch.fnmatch(base, memory.glob_pattern):
                return True
        return False

    @staticmethod
    def _matches_conversation(
        memory: Memory,
        conversation_id: str | None,
    ) -> bool:
        if not memory.conversation_id:
            return True
        return memory.conversation_id == conversation_id

    def _filter_memories_for_scope(
        self,
        memories: list[Memory],
        *,
        active_files: list[str] | None,
        conversation_id: str | None,
        include_manual: bool,
        auto_only: bool = False,
        limit: int | None = None,
    ) -> list[Memory]:
        filtered: list[Memory] = []
        for memory in memories:
            if not include_manual and memory.trigger == MemoryTrigger.MANUAL:
                continue
            if auto_only and not memory.trigger.auto_activates():
                continue
            if not auto_only and not memory.trigger.searchable():
                continue
            if not self._matches_conversation(memory, conversation_id):
                continue
            if not self._matches_active_files(memory, active_files):
                continue
            filtered.append(memory)
            if limit is not None and len(filtered) >= limit:
                break
        return filtered

    def _get_prompt_retrieved_memories(
        self,
        *,
        query: str | None,
        active_files: list[str] | None,
        conversation_id: str | None,
        limit: int,
        exclude_ids: set[str] | None = None,
    ) -> list[Memory]:
        if limit <= 0:
            return []
        normalized = (query or "").strip()
        if not normalized:
            return []

        exclude_ids = exclude_ids or set()
        results = self.search_memories(
            normalized,
            active_files=active_files,
            conversation_id=conversation_id,
            limit=limit * 2,
            include_manual=False,
        )
        filtered: list[Memory] = []
        seen_contents: set[str] = set()
        for memory in results:
            if memory.id in exclude_ids:
                continue
            if not self._matches_behavior_activation_query(memory, normalized):
                continue
            if memory.content in seen_contents:
                continue
            filtered.append(memory)
            seen_contents.add(memory.content)
            if len(filtered) >= limit:
                break
        return filtered

    def _matches_activation_query(self, memory: Memory, query: str) -> bool:
        context_key = self._profile_context_key(memory.content.lower())
        if not context_key:
            return True
        query_terms = {
            self._canonical_query_token(term)
            for term in self._build_query_terms(query)
            if self._canonical_query_token(term)
        }
        if not query_terms:
            return False
        context_terms = {
            self._canonical_query_token(term)
            for term in context_key.split("_")
            if self._canonical_query_token(term)
        }
        return bool(query_terms & context_terms)

    def _matches_behavior_activation_query(self, memory: Memory, query: str) -> bool:
        if not self._is_behavior_memory(memory.content, memory.tags):
            return True

        query_lower = query.lower()
        query_terms = {
            self._canonical_query_token(term)
            for term in self._build_query_terms(query)
            if self._canonical_query_token(term)
        }
        tag_set = {tag.lower() for tag in memory.tags}

        action_terms = {
            "fix", "bug", "patch", "change", "update", "edit", "modify", "implement",
            "refactor", "rewrite", "add", "remove", "create", "safe", "safely",
            "failing", "failure", "regression", "task",
        }
        verification_terms = {
            "verify", "verification", "test", "testing", "pytest", "check", "checks",
            "assert", "lint", "compile", "regression",
        }
        search_terms = {
            "find", "search", "locate", "where", "trace", "reference", "references",
            "usage", "grep", "inspect", "context",
        }
        action_markers = ("修", "改", "实现", "重构", "排查", "定位", "更新", "修改")
        verification_markers = ("测", "验证", "回归", "测试", "检查")
        search_markers = ("查", "找", "搜", "定位", "引用")

        has_action = bool(query_terms & action_terms) or any(marker in query_lower for marker in action_markers)
        has_verification = bool(query_terms & verification_terms) or any(marker in query_lower for marker in verification_markers)
        has_search = bool(query_terms & search_terms) or any(marker in query_lower for marker in search_markers)
        has_search = has_search or self._query_requests_search_guidance(query_lower)
        blocks_verification = self._query_blocks_behavior_verification(query_lower)
        blocks_modification = self._query_blocks_behavior_modification(query_lower)
        explanation_only = self._query_prefers_behavior_free_explanation(query_lower)

        if blocks_verification:
            has_verification = False
        if explanation_only and blocks_modification:
            has_action = False
        if blocks_modification and has_search:
            has_action = False

        if "code_search" in tag_set:
            return has_action or has_search
        if "inspection" in tag_set:
            return has_action or has_search
        if "verification" in tag_set:
            if blocks_verification:
                return False
            return has_action or has_verification
        if "terminal_verification" in tag_set:
            if blocks_verification:
                return False
            return has_action or has_verification
        if "multi_step" in tag_set:
            if blocks_verification and not (has_action or has_search):
                return False
            return has_action or has_verification or has_search
        return has_action or has_verification or has_search

    def _matches_auto_generated_activation_query(self, memory: Memory, query: str) -> bool:
        if memory.trigger != MemoryTrigger.ALWAYS_ON:
            return True
        if memory.source != MemorySource.CASCADE:
            return True
        if self._is_profile_memory(memory.content, memory.tags):
            return True
        if self._is_behavior_memory(memory.content, memory.tags):
            return True
        return self._query_match_score(memory, query) > 0

    @staticmethod
    def _query_blocks_behavior_verification(query_lower: str) -> bool:
        verification_patterns = (
            r"\b(?:do\s+not|don't|dont|without|skip|avoid)\s+(?:run\s+)?(?:tests?|testing|verify(?:ing)?|verification|checks?)\b",
            r"\b(?:no\s+tests?|no\s+testing)\b",
            r"\b(?:no\s+need\s+to|no\s+need\s+for)\s+(?:run\s+)?(?:tests?|testing|verify(?:ing)?|verification)\b",
        )
        verification_markers = (
            "不要测试",
            "不要运行测试",
            "不要跑测试",
            "别测试",
            "别跑测试",
            "先不要测试",
            "不用测试",
            "不需要测试",
            "无需测试",
            "不要验证",
            "不用验证",
            "不需要验证",
            "无需验证",
        )
        return any(re.search(pattern, query_lower) for pattern in verification_patterns) or any(
            marker in query_lower for marker in verification_markers
        )

    @staticmethod
    def _query_blocks_behavior_modification(query_lower: str) -> bool:
        modification_patterns = (
            r"\b(?:do\s+not|don't|dont|without|skip|avoid)\s+(?:change|edit|modify|update|rewrite|patch|touch)\b",
            r"\bdo\s+not\s+change\s+files?\b",
            r"\bdo\s+not\s+modify\s+(?:anything|files?)\b",
        )
        modification_markers = (
            "不要改",
            "别改",
            "不要修改",
            "不修改",
            "不要动",
            "别动",
            "不要改文件",
            "不要修改文件",
        )
        return any(re.search(pattern, query_lower) for pattern in modification_patterns) or any(
            marker in query_lower for marker in modification_markers
        )

    @staticmethod
    def _query_prefers_behavior_free_explanation(query_lower: str) -> bool:
        explanation_patterns = (
            r"\b(?:just|only)\s+(?:explain|describe|tell\s+me|walk\s+me\s+through)\b",
            r"\b(?:tell\s+me|explain)\s+(?:the\s+)?(?:reason|why|likely\s+fix)\b",
        )
        explanation_markers = (
            "只告诉我",
            "只解释",
            "只说明",
            "只讲",
            "失败原因",
            "原因是什么",
            "为什么",
        )
        return any(re.search(pattern, query_lower) for pattern in explanation_patterns) or any(
            marker in query_lower for marker in explanation_markers
        )

    @staticmethod
    def _query_requests_search_guidance(query_lower: str) -> bool:
        search_guidance_patterns = (
            r"\bwhere\s+(?:to\s+)?look\b",
            r"\blook\s+first\b",
            r"\bwhere\s+should\s+i\s+start\b",
            r"\bwhat\s+should\s+i\s+inspect\s+first\b",
        )
        search_guidance_markers = (
            "先看哪里",
            "先看哪",
            "从哪里看",
            "从哪看",
            "先从哪",
            "先查哪里",
        )
        return any(re.search(pattern, query_lower) for pattern in search_guidance_patterns) or any(
            marker in query_lower for marker in search_guidance_markers
        )

    def _rerank_search_results(
        self,
        memories: list[Memory],
        *,
        query: str,
        limit: int,
    ) -> list[Memory]:
        if not memories:
            return []
        if len(memories) == 1:
            return memories[:limit] if limit > 0 else memories
        memories = list(memories)
        memories.sort(
            key=lambda memory: (
                self._query_match_score(memory, query),
                memory.access_count,
                memory.updated_at,
            ),
            reverse=True,
        )
        if limit > 0:
            return memories[:limit]
        return memories

    @staticmethod
    def _query_match_score(memory: Memory, query: str) -> int:
        terms = MemoryManager._build_query_terms(query)
        if not terms:
            return 0

        query_roots = {
            MemoryManager._canonical_query_token(term)
            for term in terms
            if MemoryManager._canonical_query_token(term)
        }
        if not query_roots:
            return 0

        text_tokens = {
            MemoryManager._canonical_query_token(token)
            for token in re.findall(r"[a-z0-9_/-]{2,}", memory.content.lower())
            if MemoryManager._canonical_query_token(token)
        }
        tag_tokens = {
            MemoryManager._canonical_query_token(token)
            for token in memory.tags
            if MemoryManager._canonical_query_token(token)
        }

        score = 0
        score += 5 * len(query_roots & tag_tokens)
        score += 3 * len(query_roots & text_tokens)
        return score

    @staticmethod
    def _build_query_terms(query: str) -> list[str]:
        try:
            from cortex.memory.hybrid_search import build_query_terms
            return build_query_terms(query)
        except Exception:
            return [token.lower() for token in query.split() if len(token) >= 2]

    @staticmethod
    def _canonical_query_token(token: str) -> str:
        normalized = token.strip().lower()
        if len(normalized) <= 1:
            return normalized or ""
        if len(normalized) > 4 and normalized.endswith("ies"):
            return normalized[:-3] + "y"
        if len(normalized) > 3 and normalized.endswith("es"):
            return normalized[:-2]
        if len(normalized) > 3 and normalized.endswith("s"):
            return normalized[:-1]
        return normalized

    @staticmethod
    def _should_use_fuzzy_dedup(content: str, existing: str) -> bool:
        return min(len(content), len(existing)) >= 48

    def _find_duplicate(
        self,
        content: str,
        *,
        conversation_id: str | None = None,
        threshold: float = 0.96,
    ) -> Memory | None:
        """Fuzzy duplicate detection using hash + SequenceMatcher."""
        if not self._conn:
            return None
        # Fast path: exact hash match
        content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE hash = ? AND source != 'import'",
            (content_hash,),
        ).fetchall()
        for row in rows:
            memory = self._row_to_memory(row)
            if self._is_same_scope(memory, conversation_id):
                return memory

        # Slow path: fuzzy match on recent non-import memories
        content_lower = content.lower()
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE source != 'import' "
            "ORDER BY updated_at DESC LIMIT 100"
        ).fetchall()
        for row in rows:
            memory = self._row_to_memory(row)
            if not self._is_same_scope(memory, conversation_id):
                continue
            existing_lower = row["text"].lower()
            if content_lower == existing_lower:
                return memory
            if content_lower in existing_lower or existing_lower in content_lower:
                return memory
            if not self._should_use_fuzzy_dedup(content_lower, existing_lower):
                continue
            if difflib.SequenceMatcher(None, content_lower, existing_lower).ratio() > threshold:
                return memory
        return None

    def _find_vector_duplicate(
        self,
        query_vec: list[float],
        *,
        conversation_id: str | None = None,
        threshold: float = 0.92,
    ) -> Memory | None:
        """Semantic duplicate detection via vector similarity."""
        if not self._conn or not self._features.get("vec_available"):
            return None
        try:
            from cortex.memory.vectorstore import search_knn, distance_to_score
            results = search_knn(self._conn, query_vec, k=5)
            if not results:
                return None
            for chunk_id, distance in results:
                score = distance_to_score(distance)
                if score < threshold:
                    continue
                row = self._conn.execute(
                    "SELECT * FROM chunks WHERE id = ? AND source != 'import'",
                    (chunk_id,),
                ).fetchone()
                if not row:
                    continue
                memory = self._row_to_memory(row)
                if not self._is_same_scope(memory, conversation_id):
                    continue
                logger.debug(
                    "Vec dedup: score=%.3f for '%s' ≈ '%s'",
                    score, row["text"][:40], chunk_id,
                )
                return memory
        except (OSError, ValueError) as e:
            logger.debug("Vec dedup check failed: %s", e)
        return None

    @staticmethod
    def _auto_memory_trigger(content: str, tags: list[str]) -> MemoryTrigger:
        if MemoryManager._is_profile_memory(content, tags):
            return MemoryTrigger.ALWAYS_ON
        return MemoryTrigger.MODEL_DECISION

    @classmethod
    def _auto_memory_conversation_scope(
        cls,
        *,
        content: str,
        tags: list[str],
        trigger: MemoryTrigger,
        conversation_text: str,
        conversation_id: str | None,
    ) -> str | None:
        if trigger != MemoryTrigger.ALWAYS_ON:
            return conversation_id
        if conversation_id and cls._should_scope_profile_memory_to_conversation(
            content,
            tags,
            conversation_text,
        ):
            return conversation_id
        return None

    @classmethod
    def _should_scope_profile_memory_to_conversation(
        cls,
        content: str,
        tags: list[str],
        conversation_text: str,
    ) -> bool:
        if not cls._is_profile_memory(content, tags):
            return False
        if cls._contains_session_scope_marker(content):
            return True

        normalized_conversation = conversation_text.lower()
        if not cls._contains_session_scope_marker(normalized_conversation):
            return False

        tokens = cls._profile_memory_match_tokens(content, tags)
        if not tokens:
            return False

        normalized_conversation = re.sub(r"\s+", " ", normalized_conversation)
        for marker in cls._session_scope_markers():
            start = 0
            while True:
                index = normalized_conversation.find(marker, start)
                if index < 0:
                    break
                window_start = max(0, index - 120)
                window_end = min(len(normalized_conversation), index + len(marker) + 200)
                window = normalized_conversation[window_start:window_end]
                if any(token in window for token in tokens):
                    return True
                start = index + len(marker)
        return False

    @staticmethod
    def _session_scope_markers() -> tuple[str, ...]:
        return (
            "this conversation",
            "this session",
            "for now",
            "temporar",
            "this migration",
            "only for this",
            "just for this",
            "do not keep",
            "don't keep",
            "not keep",
            "long-term",
            "permanent",
            "这次",
            "暂时",
            "今天先",
            "别记住",
            "不要记住",
            "不要长期",
        )

    @classmethod
    def _contains_session_scope_marker(cls, text: str) -> bool:
        lowered = text.lower()
        return any(marker in lowered for marker in cls._session_scope_markers())

    @classmethod
    def _profile_memory_match_tokens(cls, content: str, tags: list[str]) -> set[str]:
        content_lower = content.lower()
        tokens: set[str] = set()
        if "chinese" in content_lower or "中文" in content_lower:
            tokens.update({"chinese", "中文"})
        if "english" in content_lower or "英文" in content_lower:
            tokens.update({"english", "英文"})
        if "markdown" in content_lower:
            tokens.add("markdown")
        if "json" in content_lower:
            tokens.add("json")
        if "yaml" in content_lower:
            tokens.add("yaml")
        if "bullet" in content_lower:
            tokens.add("bullet")
        if any(token in content_lower for token in ("concise", "brief", "short", "简洁")):
            tokens.update({"concise", "brief", "short", "简洁"})
        if any(token in content_lower for token in ("detailed", "verbose", "详细")):
            tokens.update({"detailed", "verbose", "详细"})
        context_key = cls._profile_context_key(content_lower)
        if context_key:
            tokens.update(term for term in context_key.split("_") if term)
        return tokens

    @staticmethod
    def _is_behavior_memory(content: str, tags: list[str]) -> bool:
        tag_set = {tag.lower() for tag in tags}
        content_lower = content.lower()
        if {"question_pattern", "user_goal"} & tag_set:
            return False
        if "behavior" in tag_set:
            return True
        return content_lower.startswith("user usually ") or content_lower.startswith("user often ")

    @staticmethod
    def _is_question_memory(content: str, tags: list[str]) -> bool:
        tag_set = {tag.lower() for tag in tags}
        content_lower = content.lower()
        if {"question_pattern", "user_goal"} & tag_set:
            return True
        return (
            content_lower.startswith("user repeatedly asks ")
            or content_lower.startswith("user asks for ")
            or content_lower.startswith("user is focused on whether ")
            or content_lower.startswith("user wants memory to ")
        )

    @staticmethod
    def _is_profile_memory(content: str, tags: list[str]) -> bool:
        if MemoryManager._is_behavior_memory(content, tags):
            return False
        if MemoryManager._is_question_memory(content, tags):
            return False
        tag_set = {tag.lower() for tag in tags}
        content_lower = content.lower()
        if {"preference", "language", "format", "workstyle"} & tag_set:
            return True
        if "user prefers" in content_lower or "prefers " in content_lower:
            return True
        if content_lower.startswith("the user prefers"):
            return True
        return False

    @classmethod
    def _profile_slot(cls, content: str, tags: list[str]) -> str | None:
        if not cls._is_profile_memory(content, tags):
            return None
        tag_set = {tag.lower() for tag in tags}
        content_lower = content.lower()
        if "language" in tag_set:
            return cls._qualified_profile_slot("response_language", content_lower)
        if "format" in tag_set:
            return cls._qualified_profile_slot("response_format", content_lower)
        if "workstyle" in tag_set:
            if any(token in content_lower for token in ("concise", "brief", "verbose", "detailed")):
                return cls._qualified_profile_slot("response_verbosity", content_lower)
            return cls._qualified_profile_slot("response_workstyle", content_lower)
        if "preference" in tag_set:
            if any(token in content_lower for token in ("markdown", "json", "yaml", "xml", "table", "bullet")):
                return cls._qualified_profile_slot("response_format", content_lower)
            if any(token in content_lower for token in ("concise", "brief", "verbose", "detailed")):
                return cls._qualified_profile_slot("response_verbosity", content_lower)
        return None

    @classmethod
    def _qualified_profile_slot(cls, base: str, content_lower: str) -> str:
        context = cls._profile_context_key(content_lower)
        if not context:
            return base
        return f"{base}::{context}"

    @staticmethod
    def _profile_context_key(content_lower: str) -> str | None:
        for marker in (" for ", " when ", " during "):
            if marker not in content_lower:
                continue
            tail = content_lower.split(marker, 1)[1]
            tail = re.split(r"[.!?;,]", tail, maxsplit=1)[0]
            tail = re.sub(r"\b(?:the|a|an|this|that|future|all|any)\b", " ", tail)
            tail = re.sub(r"[^a-z0-9]+", "_", tail).strip("_")
            tail = re.sub(
                r"^(?:discussing|handling|describing|explaining|summarizing|talking_about|working_on|using)_+",
                "",
                tail,
            )
            if tail:
                return tail[:48]
        return None

    def _find_profile_slot_memories(
        self,
        slot: str,
        *,
        conversation_id: str | None,
    ) -> list[Memory]:
        if not self._conn:
            return []
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE trigger = 'always_on' ORDER BY updated_at DESC"
        ).fetchall()
        matches: list[Memory] = []
        for row in rows:
            memory = self._row_to_memory(row)
            if not self._is_same_scope(memory, conversation_id):
                continue
            if self._profile_slot(memory.content, memory.tags) != slot:
                continue
            matches.append(memory)
        return matches

    @classmethod
    def _activated_memory_sort_key(cls, memory: Memory) -> tuple[int, int, float]:
        priority = 0
        if memory.trigger == MemoryTrigger.GLOB:
            priority += 40
        elif memory.trigger == MemoryTrigger.ALWAYS_ON:
            priority += 20
        if cls._is_profile_memory(memory.content, memory.tags):
            priority += 40
        elif cls._is_behavior_memory(memory.content, memory.tags):
            priority += 30
        elif cls._is_question_memory(memory.content, memory.tags):
            priority += 35
        return (priority, memory.access_count, memory.updated_at)

    def _batch_get_memories(self, chunk_ids: list[str]) -> list[Memory]:
        """Batch fetch memories by IDs + update access_count."""
        if not self._conn or not chunk_ids:
            return []
        placeholders = ",".join("?" * len(chunk_ids))
        rows = self._conn.execute(
            f"SELECT * FROM chunks WHERE id IN ({placeholders})",
            chunk_ids,
        ).fetchall()
        # Update access counts in batch
        now = time.time()
        try:
            self._conn.execute(
                f"UPDATE chunks SET access_count = access_count + 1 WHERE id IN ({placeholders})",
                chunk_ids,
            )
        except OSError:
            pass  # Non-critical
        # Build map and preserve input order
        by_id = {r["id"]: self._row_to_memory(r) for r in rows}
        return [by_id[cid] for cid in chunk_ids if cid in by_id]

    def _row_to_memory(self, row) -> Memory:
        """Convert a SQLite row to a Memory object."""
        meta = {}
        try:
            model_val = row["model"] if row["model"] else ""
            meta = json.loads(model_val) if model_val else {}
        except (json.JSONDecodeError, TypeError, KeyError):
            pass

        # Use dedicated columns (tags, trigger), fall back to meta for old rows
        try:
            tags_raw = row["tags"] or ""
        except (KeyError, IndexError):
            tags_raw = ""
        tags = [t.strip() for t in tags_raw.split(",") if t.strip()] if tags_raw else meta.get("tags", [])

        try:
            trigger_raw = row["trigger"] or ""
        except (KeyError, IndexError):
            trigger_raw = ""
        try:
            trigger = MemoryTrigger(trigger_raw) if trigger_raw else MemoryTrigger(meta.get("trigger", "model_decision"))
        except ValueError:
            trigger = MemoryTrigger.MODEL_DECISION

        try:
            source = MemorySource(row["source"])
        except ValueError:
            source = MemorySource.USER

        # Read access_count
        try:
            access_count = row["access_count"] or 0
        except (KeyError, IndexError):
            access_count = 0

        return Memory(
            id=row["id"],
            content=row["text"],
            source=source,
            trigger=trigger,
            glob_pattern=meta.get("glob_pattern"),
            tags=tags,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            access_count=access_count,
            conversation_id=meta.get("conversation_id"),
            metadata=meta.get("metadata", {}),
        )

    def _normalize_tags(self, tags: list[str]) -> list[str]:
        seen: set[str] = set()
        normalized: list[str] = []
        for tag in tags:
            value = tag.strip().lower()
            if not value or value in seen:
                continue
            seen.add(value)
            normalized.append(value[:40])
        return normalized[:5]

    def _invalidate_digest_cache(self, conversation_id: str | None = None) -> None:
        if conversation_id is None:
            self._digest_cache.clear()
        else:
            keys_to_remove = [k for k in self._digest_cache if k[1] in (None, conversation_id)]
            for k in keys_to_remove:
                self._digest_cache.pop(k, None)

    def _log_action(self, action: MemoryActionType, memory: Memory) -> None:
        entry = {
            "action": action.value,
            "memory_id": memory.id,
            "content_preview": memory.content[:80],
            "source": memory.source.value,
            "trigger": memory.trigger.value,
            "timestamp": time.time(),
        }
        self._action_log.append(entry)
        if self._audit_dir:
            try:
                path = os.path.join(self._audit_dir, "action_log.jsonl")
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                pass


_AUTO_SUMMARIZE_PROMPT = """You are a memory extraction system. Analyze the following conversation and decide if it contains any knowledge worth remembering for future conversations.

IMPORTANT RULES:
1. Only extract genuinely valuable knowledge: preferences, decisions, conventions, important user/project facts, durable bug notes.
2. If the conversation is trivial, return [].
3. Each memory must be a concise, self-contained statement.
4. Do NOT save raw dialogue. Distill it into reusable knowledge.
5. Return at most {max_items} memories.
6. Every memory MUST include 1-5 relevant tags.
7. Avoid duplicates or weak paraphrases of the same fact.

Examples of worth remembering:
- {{"content": "User prefers responses in Chinese", "tags": ["preference", "language"]}}
- {{"content": "Project uses Python 3.10 with type hints", "tags": ["python", "project-setup"]}}
- {{"content": "Avatar uploads above 5 MB crash the service", "tags": ["bug", "uploads", "avatar"]}}

Respond with a JSON array. Each element:
{{"content": "...", "tags": ["tag1", "tag2"]}}

If nothing is worth remembering, respond with: []

---
CONVERSATION:
{conversation}
---

Respond with ONLY the JSON array, no explanation:"""
