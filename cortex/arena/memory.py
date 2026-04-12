"""Arena memory — layered memory store with digesting and keyword retrieval."""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how",
    "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "we",
    "with", "you", "your", "our",
}


def _tokenize(text: str) -> set[str]:
    tokens = set(re.findall(r"[A-Za-z0-9_]{2,}", (text or "").lower()))
    return {token for token in tokens if token not in _STOPWORDS}


@dataclass
class MemoryEntry:
    entry_id: str
    content: str
    tags: list[str] = field(default_factory=list)
    source_refs: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "content": self.content,
            "tags": list(self.tags),
            "source_refs": list(self.source_refs),
            "created_at": self.created_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MemoryEntry:
        return cls(
            entry_id=str(data.get("entry_id") or uuid.uuid4().hex[:16]),
            content=str(data.get("content") or ""),
            tags=[str(tag) for tag in list(data.get("tags") or [])],
            source_refs=[str(ref) for ref in list(data.get("source_refs") or [])],
            created_at=float(data.get("created_at") or time.time()),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class MemoryDigest:
    digest_id: str
    summary: str
    entry_ids: list[str]
    keywords: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "digest_id": self.digest_id,
            "summary": self.summary,
            "entry_ids": list(self.entry_ids),
            "keywords": list(self.keywords),
            "created_at": self.created_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MemoryDigest:
        return cls(
            digest_id=str(data.get("digest_id") or uuid.uuid4().hex[:16]),
            summary=str(data.get("summary") or ""),
            entry_ids=[str(entry_id) for entry_id in list(data.get("entry_ids") or [])],
            keywords=[str(keyword) for keyword in list(data.get("keywords") or [])],
            created_at=float(data.get("created_at") or time.time()),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class MemorySearchHit:
    kind: str
    text: str
    score: float
    ref_id: str


@dataclass
class LayeredMemoryStore:
    """
    Unlimited memory store with lightweight digesting and retrieval.

    Raw entries are never truncated. Prompt assembly uses a budgeted subset.
    """
    entries: list[MemoryEntry] = field(default_factory=list)
    digests: list[MemoryDigest] = field(default_factory=list)
    _token_index: dict[str, set[str]] = field(default_factory=dict)
    _undigested_entry_ids: list[str] = field(default_factory=list)
    digest_every: int = 8

    def add(
        self,
        content: str,
        *,
        tags: list[str] | None = None,
        source_refs: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> MemoryEntry:
        entry = MemoryEntry(
            entry_id=uuid.uuid4().hex[:16],
            content=content.strip(),
            tags=list(tags or []),
            source_refs=list(source_refs or []),
            metadata=dict(metadata or {}),
        )
        self.entries.append(entry)
        self._undigested_entry_ids.append(entry.entry_id)
        self._index_entry(entry)
        self._maybe_digest()
        return entry

    def _index_entry(self, entry: MemoryEntry) -> None:
        tokens = _tokenize(entry.content)
        tokens.update(_tokenize(" ".join(entry.tags)))
        for token in tokens:
            self._token_index.setdefault(token, set()).add(entry.entry_id)

    def _maybe_digest(self) -> None:
        if len(self._undigested_entry_ids) < self.digest_every:
            return
        pending = self._undigested_entry_ids[: self.digest_every]
        self._undigested_entry_ids = self._undigested_entry_ids[self.digest_every :]
        entry_map = {entry.entry_id: entry for entry in self.entries}
        batch = [entry_map[eid] for eid in pending if eid in entry_map]
        if not batch:
            return
        keywords = self._top_keywords(batch, limit=6)
        summary_lines = []
        for entry in batch:
            line = entry.content[:120].strip()
            if line:
                summary_lines.append(f"- {line}")
        summary = " | ".join(summary_lines)
        digest = MemoryDigest(
            digest_id=uuid.uuid4().hex[:16],
            summary=summary,
            entry_ids=[entry.entry_id for entry in batch],
            keywords=keywords,
        )
        self.digests.append(digest)

    def _top_keywords(self, entries: list[MemoryEntry], limit: int = 6) -> list[str]:
        counts: dict[str, int] = {}
        for entry in entries:
            for token in _tokenize(entry.content):
                counts[token] = counts.get(token, 0) + 1
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return [token for token, _ in ranked[:limit]]

    def stats(self) -> dict[str, int]:
        return {
            "entry_count": len(self.entries),
            "digest_count": len(self.digests),
            "indexed_terms": len(self._token_index),
            "undigested_count": len(self._undigested_entry_ids),
        }

    def search(self, query: str, limit: int = 6) -> list[MemorySearchHit]:
        def _fallback_hits() -> list[MemorySearchHit]:
            fallback: list[MemorySearchHit] = []
            for digest in self.digests[-2:]:
                fallback.append(
                    MemorySearchHit(
                        kind="digest",
                        text=digest.summary,
                        score=1.0,
                        ref_id=digest.digest_id,
                    )
                )
            for entry in self.entries[-2:]:
                fallback.append(
                    MemorySearchHit(
                        kind="entry",
                        text=entry.content,
                        score=1.0,
                        ref_id=entry.entry_id,
                    )
                )
            return fallback[:limit]

        query_tokens = _tokenize(query)
        hits: list[MemorySearchHit] = []
        if not query_tokens:
            return _fallback_hits()

        matched_entry_ids: set[str] = set()
        for token in query_tokens:
            matched_entry_ids.update(self._token_index.get(token, set()))

        entry_map = {entry.entry_id: entry for entry in self.entries}
        for entry_id in matched_entry_ids:
            entry = entry_map.get(entry_id)
            if not entry:
                continue
            overlap = len(query_tokens & _tokenize(entry.content))
            tag_overlap = len(query_tokens & _tokenize(" ".join(entry.tags)))
            score = overlap * 2 + tag_overlap + 1
            hits.append(
                MemorySearchHit(
                    kind="entry",
                    text=entry.content,
                    score=float(score),
                    ref_id=entry.entry_id,
                )
            )

        for digest in self.digests:
            overlap = len(query_tokens & set(digest.keywords))
            if overlap:
                hits.append(
                    MemorySearchHit(
                        kind="digest",
                        text=digest.summary,
                        score=float(overlap * 3),
                        ref_id=digest.digest_id,
                    )
                )

        hits.sort(key=lambda hit: (-hit.score, hit.kind != "digest"))
        if not hits:
            return _fallback_hits()
        return hits[:limit]

    def assemble_context(
        self,
        *,
        query: str,
        char_budget: int,
        tag: str,
    ) -> str:
        hits = self.search(query, limit=12)
        if not hits:
            return ""

        lines: list[str] = []
        used = 0
        for hit in hits:
            prefix = "[digest]" if hit.kind == "digest" else "[detail]"
            line = f"- {prefix} {hit.text.strip()}"
            additional = len(line) + 1
            if lines and used + additional > char_budget:
                break
            if not lines and additional > char_budget:
                line = line[: max(0, char_budget - 4)].rstrip() + "..."
                additional = len(line) + 1
            lines.append(line)
            used += additional
        if not lines:
            return ""
        return f"<{tag}>\n" + "\n".join(lines) + f"\n</{tag}>"

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": [entry.to_dict() for entry in self.entries],
            "digests": [digest.to_dict() for digest in self.digests],
            "stats": self.stats(),
            "digest_every": self.digest_every,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LayeredMemoryStore:
        store = cls(digest_every=max(1, int(data.get("digest_every") or 8)))
        store.entries = [
            MemoryEntry.from_dict(item)
            for item in list(data.get("entries") or [])
            if isinstance(item, dict)
        ]
        store.digests = [
            MemoryDigest.from_dict(item)
            for item in list(data.get("digests") or [])
            if isinstance(item, dict)
        ]
        store._token_index = {}
        for entry in store.entries:
            store._index_entry(entry)
        digested_entry_ids = {
            entry_id
            for digest in store.digests
            for entry_id in digest.entry_ids
        }
        store._undigested_entry_ids = [
            entry.entry_id for entry in store.entries
            if entry.entry_id not in digested_entry_ids
        ]
        return store


@dataclass
class ParticipantMemory:
    """
    Layered personal memory for one agent in one arena.

    Unlimited storage; only context assembly is budgeted.
    """
    store: LayeredMemoryStore = field(default_factory=LayeredMemoryStore)

    def add(
        self,
        note: str,
        *,
        tags: list[str] | None = None,
        source_refs: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> MemoryEntry:
        return self.store.add(
            note,
            tags=tags,
            source_refs=source_refs,
            metadata=metadata,
        )

    def render(self, query: str, char_budget: int = 1200) -> str:
        return self.store.assemble_context(
            query=query,
            char_budget=char_budget,
            tag="your_memory",
        )

    def to_list(self) -> list[str]:
        return [entry.content for entry in self.store.entries]

    def stats(self) -> dict[str, int]:
        return self.store.stats()

    def to_dict(self) -> dict[str, Any]:
        return self.store.to_dict()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ParticipantMemory:
        return cls(store=LayeredMemoryStore.from_dict(data if isinstance(data, dict) else {}))
