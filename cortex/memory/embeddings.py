"""
Embedding adapter — generates text embeddings using the OpenAI-compatible API.

Default provider: SiliconFlow (硅基流动)
Default model: BAAI/bge-m3 (1024 dims, 8192 tokens, multilingual)

Uses the same OpenAI Python SDK already available in cortex.llm.client.
Supports any provider that exposes /v1/embeddings (OpenAI, SiliconFlow, etc.).
"""

from __future__ import annotations

import hashlib
import logging
import os
import struct
import time
from typing import Any

logger = logging.getLogger(__name__)

# ── Default configuration (SiliconFlow + BAAI/bge-m3) ──
DEFAULT_EMBEDDING_MODEL = "BAAI/bge-m3"
DEFAULT_EMBEDDING_DIMS = 1024
DEFAULT_EMBEDDING_API_BASE = "https://api.siliconflow.cn/v1/"
MAX_BATCH_SIZE = 64  # Max texts per API call
MAX_INPUT_TOKENS = 8191  # bge-m3 supports 8192


class EmbeddingProvider:
    """
    Generates text embeddings via OpenAI-compatible API.

    Caches results in SQLite (as BLOB) to avoid recomputation.
    """

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
        model: str | None = None,
        dims: int | None = None,
        cache_db = None,
    ) -> None:
        # Read from env with fallbacks
        self.model = model or os.environ.get("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)
        self.dims = dims or int(os.environ.get("EMBEDDING_DIMS", str(DEFAULT_EMBEDDING_DIMS)))
        self._api_key = (
            api_key
            or os.environ.get("EMBEDDING_API_KEY")
            or os.environ.get("SILICON_API_KEY")
        )
        self._api_base = (
            api_base
            or os.environ.get("EMBEDDING_API_BASE")
            or os.environ.get("SILICON_API_BASE")
            or DEFAULT_EMBEDDING_API_BASE
        )
        self._client = None
        self._cache_db = cache_db
        self._provider_key = f"{self._api_base}:{self.model}"

    def _get_client(self):
        """Lazy-initialize the OpenAI client for embeddings."""
        if self._client is None:
            import openai

            kwargs: dict[str, Any] = {}
            if self._api_key:
                kwargs["api_key"] = self._api_key
            if self._api_base:
                kwargs["base_url"] = self._api_base
            kwargs["timeout"] = 30.0
            self._client = openai.OpenAI(**kwargs)
        return self._client

    def embed_text(self, text: str) -> list[float]:
        """Embed a single text string. Returns vector of floats."""
        results = self.embed_batch([text])
        return results[0] if results else [0.0] * self.dims

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """
        Embed multiple texts. Uses cache where possible.

        Returns list of embedding vectors, one per input text.
        """
        if not texts:
            return []

        # Check cache first
        text_hashes = [_text_hash(t) for t in texts]
        cached: dict[str, list[float]] = {}
        uncached_indices: list[int] = []

        if self._cache_db:
            for i, h in enumerate(text_hashes):
                cached_vec = self._get_cached(h)
                if cached_vec is not None:
                    cached[h] = cached_vec
                else:
                    uncached_indices.append(i)
        else:
            uncached_indices = list(range(len(texts)))

        # Compute embeddings for uncached texts
        if uncached_indices:
            uncached_texts = [texts[i] for i in uncached_indices]
            try:
                new_embeddings = self._call_api(uncached_texts)
                for idx, emb in zip(uncached_indices, new_embeddings):
                    h = text_hashes[idx]
                    cached[h] = emb
                    if self._cache_db:
                        self._put_cached(h, emb)
            except Exception as e:
                logger.error("Embedding API call failed: %s", e)
                # Return zero vectors for failed embeddings
                for idx in uncached_indices:
                    h = text_hashes[idx]
                    cached[h] = [0.0] * self.dims

        # Assemble results in original order
        return [cached[text_hashes[i]] for i in range(len(texts))]

    def _call_api(self, texts: list[str]) -> list[list[float]]:
        """Call the embedding API in batches."""
        client = self._get_client()
        all_embeddings: list[list[float]] = []

        for batch_start in range(0, len(texts), MAX_BATCH_SIZE):
            batch = texts[batch_start : batch_start + MAX_BATCH_SIZE]
            # Truncate extremely long texts
            batch = [t[: MAX_INPUT_TOKENS * 4] for t in batch]

            response = client.embeddings.create(
                model=self.model,
                input=batch,
            )
            # Sort by index to maintain order
            sorted_data = sorted(response.data, key=lambda x: x.index)
            all_embeddings.extend([d.embedding for d in sorted_data])

        return all_embeddings

    def _get_cached(self, text_hash: str) -> list[float] | None:
        """Look up embedding in cache (stored as BLOB)."""
        if not self._cache_db:
            return None
        try:
            row = self._cache_db.execute(
                "SELECT embedding, dims FROM embedding_cache "
                "WHERE provider = ? AND model = ? AND hash = ?",
                (self._provider_key, self.model, text_hash),
            ).fetchone()
            if row and row["embedding"]:
                blob = row["embedding"]
                n = row["dims"] or (len(blob) // 4)
                return list(struct.unpack(f"<{n}f", blob))
        except (OSError, ValueError, struct.error):
            pass
        return None

    def _put_cached(self, text_hash: str, embedding: list[float]) -> None:
        """Store embedding in cache as BLOB."""
        if not self._cache_db:
            return
        try:
            blob = struct.pack(f"<{len(embedding)}f", *embedding)
            self._cache_db.execute(
                """INSERT OR REPLACE INTO embedding_cache
                   (provider, model, hash, embedding, dims, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    self._provider_key,
                    self.model,
                    text_hash,
                    blob,
                    len(embedding),
                    time.time(),
                ),
            )
            self._cache_db.commit()
        except OSError as e:
            logger.warning("Failed to cache embedding: %s", e)

    def status(self) -> dict[str, Any]:
        """Return provider status info."""
        cache_count = 0
        if self._cache_db:
            try:
                row = self._cache_db.execute(
                    "SELECT COUNT(*) as c FROM embedding_cache "
                    "WHERE provider = ? AND model = ?",
                    (self._provider_key, self.model),
                ).fetchone()
                cache_count = row["c"] if row else 0
            except (OSError, ValueError):
                pass
        return {
            "provider": self._provider_key,
            "model": self.model,
            "dims": self.dims,
            "api_base": self._api_base,
            "cache_entries": cache_count,
        }

    @classmethod
    def from_env(cls, cache_db = None) -> EmbeddingProvider | None:
        """Create an EmbeddingProvider from environment variables."""
        provider = cls(cache_db=cache_db)
        if not provider._api_key:
            return None
        return provider


def _text_hash(text: str) -> str:
    """SHA-256 hash of text for cache key."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
