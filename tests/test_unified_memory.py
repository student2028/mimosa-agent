"""
Unified Memory Phase 1+2 Test Suite

Tests:
  1. schema: open_database + ensure_schema creates all tables
  2. schema: sqlite-vec vec0 virtual table loads
  3. vectorstore: serialize/deserialize roundtrip
  4. vectorstore: upsert + search_knn
  5. vectorstore: delete_vector
  6. vectorstore: batch operations
  7. vectorstore: distance_to_score
  8. embeddings: EmbeddingProvider with mock API
  9. embeddings: cache hit avoids API call
  10. embeddings: from_env() initialization
  11. hybrid_search: search_vector via sqlite-vec
  12. hybrid_search: search_keyword via FTS5
  13. hybrid_search: merge_hybrid_results
  14. hybrid_search: MMR diversification
  15. hybrid_search: temporal decay
  16. chunker: chunk_markdown (already stable, smoke test)
  17. integration: full pipeline — chunk → embed → store → search
"""

import math
import os
import struct
import time
import pytest
from unittest.mock import MagicMock, patch

from cortex.memory.schema import open_database, ensure_schema, get_schema_version, get_embedding_dims
from cortex.memory.vectorstore import (
    serialize_f32,
    deserialize_f32,
    upsert_vector,
    upsert_vectors_batch,
    delete_vector,
    delete_vectors_batch,
    search_knn,
    get_vector_count,
    distance_to_score,
)
from cortex.memory.embeddings import EmbeddingProvider, _text_hash
from cortex.memory.hybrid_search import (
    SearchResult,
    search_vector,
    search_keyword,
    merge_hybrid_results,
    apply_temporal_decay,
)
from cortex.memory.chunker import chunk_markdown, MemoryChunk


# ── Helpers ──

def make_db(tmp_path, dims=4) -> tuple:
    """Create a fresh in-memory-like DB in tmp_path with small dims for testing."""
    db_path = str(tmp_path / "test_memory.db")
    conn = open_database(db_path)
    features = ensure_schema(conn, dims=dims)
    return conn, features


def make_vec(values: list[float]) -> list[float]:
    """Helper to make a vector. Pads or truncates to length."""
    return values


def insert_test_chunk(conn, chunk_id, path="test.md", source="memory",
                      text="Hello world", start_line=1, end_line=5):
    """Insert a chunk record into the chunks table."""
    now = time.time()
    conn.execute(
        """INSERT OR REPLACE INTO chunks (id, path, source, start_line, end_line,
           hash, model, text, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (chunk_id, path, source, start_line, end_line,
         "testhash", "test-model", text, now, now),
    )
    conn.commit()


def insert_test_file(conn, path="test.md", source="memory"):
    """Insert a file record."""
    conn.execute(
        "INSERT OR REPLACE INTO files (path, source, hash, mtime, size) VALUES (?, ?, ?, ?, ?)",
        (path, source, "filehash", time.time(), 100),
    )
    conn.commit()


def insert_fts_chunk(conn, chunk_id, path="test.md", source="memory",
                     text="Hello world", start_line=1, end_line=5):
    """Insert a chunk into both chunks and FTS tables."""
    insert_test_chunk(conn, chunk_id, path, source, text, start_line, end_line)
    conn.execute(
        "INSERT INTO chunks_fts (text, id, path, source, start_line, end_line) VALUES (?, ?, ?, ?, ?, ?)",
        (text, chunk_id, path, source, start_line, end_line),
    )
    conn.commit()


# ═══════════════════════════════════════════
# 1. Schema Tests
# ═══════════════════════════════════════════

def test_01_schema_creates_tables(tmp_path):
    conn, features = make_db(tmp_path)
    # Check tables exist
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "meta" in tables
    assert "files" in tables
    assert "chunks" in tables
    assert "embedding_cache" in tables


def test_02_schema_sqlite_vec_loaded(tmp_path):
    conn, features = make_db(tmp_path)
    assert features["vec_available"] is True, f"sqlite-vec failed: {features.get('vec_error')}"
    # vec_chunks virtual table should exist
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "vec_chunks" in tables


def test_02b_schema_version_and_dims(tmp_path):
    conn, _ = make_db(tmp_path, dims=4)
    assert get_schema_version(conn) == 2
    assert get_embedding_dims(conn) == 4


# ═══════════════════════════════════════════
# 3-7. VectorStore Tests
# ═══════════════════════════════════════════

def test_03_serialize_roundtrip():
    original = [1.0, 2.5, -3.3, 0.0]
    blob = serialize_f32(original)
    assert isinstance(blob, bytes)
    assert len(blob) == 4 * 4  # 4 floats × 4 bytes
    restored = deserialize_f32(blob)
    for a, b in zip(original, restored):
        assert abs(a - b) < 1e-5


def test_04_upsert_and_knn(tmp_path):
    conn, features = make_db(tmp_path, dims=4)
    if not features["vec_available"]:
        pytest.skip("sqlite-vec not available")

    # Insert 3 vectors
    upsert_vector(conn, "c1", [1.0, 0.0, 0.0, 0.0])
    upsert_vector(conn, "c2", [0.0, 1.0, 0.0, 0.0])
    upsert_vector(conn, "c3", [0.9, 0.1, 0.0, 0.0])
    conn.commit()

    assert get_vector_count(conn) == 3

    # KNN search for [1, 0, 0, 0] should return c1 first, then c3
    results = search_knn(conn, [1.0, 0.0, 0.0, 0.0], k=3)
    assert len(results) == 3
    assert results[0][0] == "c1"  # Closest
    assert results[0][1] < 0.01  # Nearly zero distance
    assert results[1][0] == "c3"  # Second closest


def test_05_delete_vector(tmp_path):
    conn, features = make_db(tmp_path, dims=4)
    if not features["vec_available"]:
        pytest.skip("sqlite-vec not available")

    upsert_vector(conn, "c1", [1.0, 0.0, 0.0, 0.0])
    conn.commit()
    assert get_vector_count(conn) == 1

    assert delete_vector(conn, "c1")
    conn.commit()
    assert get_vector_count(conn) == 0


def test_06_batch_operations(tmp_path):
    conn, features = make_db(tmp_path, dims=4)
    if not features["vec_available"]:
        pytest.skip("sqlite-vec not available")

    items = [
        ("b1", [1.0, 0.0, 0.0, 0.0]),
        ("b2", [0.0, 1.0, 0.0, 0.0]),
        ("b3", [0.0, 0.0, 1.0, 0.0]),
    ]
    count = upsert_vectors_batch(conn, items)
    conn.commit()
    assert count == 3
    assert get_vector_count(conn) == 3

    deleted = delete_vectors_batch(conn, ["b1", "b2"])
    conn.commit()
    assert deleted == 2
    assert get_vector_count(conn) == 1


def test_07_distance_to_score():
    assert distance_to_score(0.0) == 1.0  # Perfect match
    assert 0.4 < distance_to_score(1.0) < 0.6  # 1/(1+1) = 0.5
    assert distance_to_score(100.0) < 0.02  # Very far
    assert distance_to_score(-1.0) == 1.0  # Clamp negative


# ═══════════════════════════════════════════
# 8-10. Embeddings Tests
# ═══════════════════════════════════════════

def test_08_embedding_provider_with_mock(tmp_path):
    conn, _ = make_db(tmp_path, dims=4)
    provider = EmbeddingProvider(
        api_key="test-key",
        api_base="https://fake.api/v1",
        model="test-model",
        dims=4,
        cache_db=conn,
    )

    # Mock the API call
    mock_response = MagicMock()
    mock_data_1 = MagicMock()
    mock_data_1.index = 0
    mock_data_1.embedding = [0.1, 0.2, 0.3, 0.4]
    mock_response.data = [mock_data_1]

    with patch.object(provider, "_get_client") as mock_client:
        mock_client.return_value.embeddings.create.return_value = mock_response
        result = provider.embed_text("Hello world")

    assert len(result) == 4
    assert result == [0.1, 0.2, 0.3, 0.4]


def test_09_embedding_cache_hit(tmp_path):
    conn, _ = make_db(tmp_path, dims=4)
    provider = EmbeddingProvider(
        api_key="test-key",
        api_base="https://fake.api/v1",
        model="test-model",
        dims=4,
        cache_db=conn,
    )

    # First call: mock API
    mock_response = MagicMock()
    mock_data = MagicMock()
    mock_data.index = 0
    mock_data.embedding = [0.5, 0.6, 0.7, 0.8]
    mock_response.data = [mock_data]

    with patch.object(provider, "_get_client") as mock_client:
        mock_client.return_value.embeddings.create.return_value = mock_response
        result1 = provider.embed_text("Cached text")

    # Second call: should use cache, not API
    with patch.object(provider, "_call_api") as mock_api:
        result2 = provider.embed_text("Cached text")
        mock_api.assert_not_called()

    # float32 serialization causes small precision differences
    for a, b in zip(result1, result2):
        assert abs(a - b) < 1e-5
    for a, b in zip(result1, [0.5, 0.6, 0.7, 0.8]):
        assert abs(a - b) < 1e-5


def test_10_from_env():
    with patch.dict(os.environ, {
        "EMBEDDING_MODEL": "test-model",
        "EMBEDDING_DIMS": "128",
        "EMBEDDING_API_BASE": "https://test.api/v1/",
        "EMBEDDING_API_KEY": "test-key-123",
    }):
        provider = EmbeddingProvider.from_env()
        assert provider.model == "test-model"
        assert provider.dims == 128
        status = provider.status()
        assert "test.api" in status["api_base"]


# ═══════════════════════════════════════════
# 11-15. Hybrid Search Tests
# ═══════════════════════════════════════════

def test_11_search_vector_via_sqlite_vec(tmp_path):
    conn, features = make_db(tmp_path, dims=4)
    if not features["vec_available"]:
        pytest.skip("sqlite-vec not available")

    # Insert chunks + vectors
    insert_test_chunk(conn, "s1", text="Machine learning basics")
    insert_test_chunk(conn, "s2", text="Cooking recipes")
    upsert_vector(conn, "s1", [1.0, 0.0, 0.0, 0.0])
    upsert_vector(conn, "s2", [0.0, 1.0, 0.0, 0.0])
    conn.commit()

    results = search_vector(conn, [0.9, 0.1, 0.0, 0.0], limit=5)
    assert len(results) == 2
    assert results[0].chunk_id == "s1"  # Closer to [1,0,0,0]
    assert results[0].vector_score > results[1].vector_score


def test_12_search_keyword_fts5(tmp_path):
    conn, features = make_db(tmp_path, dims=4)
    if not features["fts_available"]:
        pytest.skip("FTS5 not available")

    insert_fts_chunk(conn, "k1", text="Python programming language guide")
    insert_fts_chunk(conn, "k2", text="Java enterprise development")
    insert_fts_chunk(conn, "k3", text="Python data science tutorial")

    results = search_keyword(conn, "Python")
    assert len(results) >= 2
    paths = {r.chunk_id for r in results}
    assert "k1" in paths
    assert "k3" in paths


def test_13_merge_hybrid():
    vec_results = [
        SearchResult("c1", "a.md", "memory", 1, 5, 0.0, "ML text", vector_score=0.9),
        SearchResult("c2", "b.md", "memory", 1, 5, 0.0, "Cooking text", vector_score=0.3),
    ]
    kw_results = [
        SearchResult("c1", "a.md", "memory", 1, 5, 0.0, "ML text", text_score=0.8),
        SearchResult("c3", "c.md", "memory", 1, 5, 0.0, "New text", text_score=0.5),
    ]

    merged = merge_hybrid_results(
        vector_results=vec_results,
        keyword_results=kw_results,
        apply_mmr=False,
    )
    # c1 should be highest (both vector + keyword match)
    assert merged[0].chunk_id == "c1"
    assert merged[0].vector_score == 0.9
    assert merged[0].text_score == 0.8
    assert len(merged) == 3  # c1, c2, c3


def test_14_mmr_diversification():
    # Similar snippets should get diversified
    results = [
        SearchResult("c1", "a.md", "m", 1, 5, 0.9, "Python machine learning tutorial guide"),
        SearchResult("c2", "b.md", "m", 1, 5, 0.85, "Python machine learning tutorial intro"),
        SearchResult("c3", "c.md", "m", 1, 5, 0.7, "Cooking recipes for beginners"),
    ]
    from cortex.memory.hybrid_search import _apply_mmr
    reranked = _apply_mmr(results, lambda_param=0.5)
    assert len(reranked) == 3
    # c1 should still be first (highest relevance)
    assert reranked[0].chunk_id == "c1"


def test_15_temporal_decay(tmp_path):
    conn, features = make_db(tmp_path, dims=4)

    # Insert a file with old mtime
    conn.execute(
        "INSERT INTO files (path, source, hash, mtime, size) VALUES (?, ?, ?, ?, ?)",
        ("old.md", "memory", "h1", time.time() - 86400 * 60, 100),  # 60 days old
    )
    conn.execute(
        "INSERT INTO files (path, source, hash, mtime, size) VALUES (?, ?, ?, ?, ?)",
        ("new.md", "memory", "h2", time.time(), 100),  # Just now
    )
    conn.commit()

    results = [
        SearchResult("c1", "old.md", "memory", 1, 5, 0.9, "Old content"),
        SearchResult("c2", "new.md", "memory", 1, 5, 0.8, "New content"),
    ]

    decayed = apply_temporal_decay(results, conn, half_life_days=30)
    # New content should now rank higher despite lower initial score
    assert decayed[0].chunk_id == "c2"


# ═══════════════════════════════════════════
# 16. Chunker Smoke Test
# ═══════════════════════════════════════════

def test_16_chunker_smoke():
    content = "# Title\n\n" + "Hello world. " * 200 + "\n\n## Section\n\n" + "More text. " * 200
    chunks = chunk_markdown(content, max_tokens=128)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.start_line >= 1
        assert chunk.end_line >= chunk.start_line
        assert chunk.text
        assert chunk.hash


# ═══════════════════════════════════════════
# 17. Integration: Full Pipeline
# ═══════════════════════════════════════════

def test_17_full_pipeline(tmp_path):
    """chunk → embed(mock) → store in vec + FTS → hybrid search"""
    conn, features = make_db(tmp_path, dims=4)
    if not features["vec_available"] or not features["fts_available"]:
        pytest.skip("Need both sqlite-vec and FTS5")

    # Simulate chunking
    chunks = [
        ("c1", "Python is a great programming language", [1.0, 0.0, 0.0, 0.0]),
        ("c2", "Java is used in enterprise systems", [0.0, 1.0, 0.0, 0.0]),
        ("c3", "Python data science and machine learning", [0.9, 0.1, 0.0, 0.0]),
    ]

    insert_test_file(conn, "docs.md")
    for cid, text, vec in chunks:
        insert_test_chunk(conn, cid, path="docs.md", text=text)
        # Insert FTS entry separately (not via insert_fts_chunk which re-inserts chunk)
        conn.execute(
            "INSERT INTO chunks_fts (text, id, path, source, start_line, end_line) VALUES (?, ?, ?, ?, ?, ?)",
            (text, cid, "docs.md", "memory", 1, 5),
        )
        upsert_vector(conn, cid, vec)
    conn.commit()

    # Vector search → should find c1 and c3 close to [1,0,0,0]
    vec_results = search_vector(conn, [1.0, 0.0, 0.0, 0.0], limit=3)
    assert vec_results[0].chunk_id == "c1"

    # Keyword search → "Python" should find c1 and c3
    kw_results = search_keyword(conn, "Python")
    kw_ids = {r.chunk_id for r in kw_results}
    assert "c1" in kw_ids
    assert "c3" in kw_ids

    # Hybrid merge
    merged = merge_hybrid_results(
        vector_results=vec_results,
        keyword_results=kw_results,
        apply_mmr=True,
    )
    assert len(merged) >= 2
    # c1 should be top (high vector + keyword match)
    assert merged[0].chunk_id == "c1"
