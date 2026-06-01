"""
Unified Memory Manager — high-level API for memory operations.

SQLite + sqlite-vec backend with proper schema columns for tags/trigger,
FTS5 + vector sync on updates, fuzzy dedup, and bounded queries.
"""

from __future__ import annotations

import asyncio
import glob
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from collections import Counter
from typing import Any

from cortex.llm.message import ChatMessage, Role
from cortex.memory.activation_mixin import MemoryActivationMixin
from cortex.memory.storage_mixin import MemoryStorageMixin
from cortex.memory.auto_summarize import run_auto_summarize
from cortex.memory.core_memory import CoreMemory
from cortex.memory.entry import Memory
from cortex.memory.tool_compaction import (
    TOOL_RESULT_CLEAR_KEEP_RECENT,
    TOOL_RESULT_CLEAR_MAX_CHARS,
    compact_tool_results_for_llm,
)
from cortex.memory.types import MemoryActionType, MemorySource, MemoryTrigger

logger = logging.getLogger(__name__)

class MemoryManager(MemoryStorageMixin, MemoryActivationMixin):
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
        fetch_limit = max(limit * 20, 200) if limit > 0 else 500
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE trigger IN ('always_on', 'glob') "
            "ORDER BY updated_at DESC LIMIT ?",
            (fetch_limit,),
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
        return run_auto_summarize(
            self,
            conversation_text,
            llm_client,
            model,
            conversation_id,
            min_length=min_length,
            max_input_chars=max_input_chars,
            max_items=max_items,
        )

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
            "SELECT COUNT(*) as c FROM chunks WHERE source IN ('cascade', 'auto_cascade')"
        ).fetchone()
        count = int(row["c"]) if row else 0
        if count <= limit:
            return 0
        excess = count - limit
        # LFU: evict least accessed first, then oldest within ties
        rows = self._conn.execute(
            "SELECT id FROM chunks WHERE source IN ('cascade', 'auto_cascade') "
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
