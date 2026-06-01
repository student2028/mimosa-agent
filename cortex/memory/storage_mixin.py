"""SQLite chunk persistence helpers for MemoryManager."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from typing import Any

from cortex.memory.entry import Memory
from cortex.memory.types import MemoryActionType, MemorySource, MemoryTrigger

logger = logging.getLogger(__name__)


class MemoryStorageMixin:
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
