"""
sqlite-vec based vector storage — insert, search, delete embeddings.

Uses the vec0 virtual table created by schema.py for efficient KNN search.
Vectors are serialized as little-endian float32 BLOBs.

Accepts either sqlite3.Connection or schema.ConnectionWrapper.
"""

from __future__ import annotations

import logging
import struct
from typing import Any

logger = logging.getLogger(__name__)


def serialize_f32(vec: list[float]) -> bytes:
    """Serialize a float list into a compact little-endian float32 BLOB."""
    return struct.pack(f"<{len(vec)}f", *vec)


def deserialize_f32(blob: bytes) -> list[float]:
    """Deserialize a float32 BLOB back to a list of floats."""
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob))


def upsert_vector(
    conn,
    chunk_id: str,
    embedding: list[float],
) -> None:
    """Insert or update a vector in the vec_chunks table."""
    blob = serialize_f32(embedding)
    try:
        # sqlite-vec vec0 tables support INSERT OR REPLACE
        conn.execute(
            "INSERT OR REPLACE INTO vec_chunks (chunk_id, embedding) VALUES (?, ?)",
            (chunk_id, blob),
        )
    except (OSError, ValueError) as e:
        logger.error("Failed to upsert vector for %s: %s", chunk_id, e)
        raise


def upsert_vectors_batch(
    conn,
    items: list[tuple[str, list[float]]],
) -> int:
    """Batch-insert vectors. Returns count of successfully inserted vectors."""
    if not items:
        return 0
    count = 0
    for chunk_id, embedding in items:
        try:
            blob = serialize_f32(embedding)
            conn.execute(
                "INSERT OR REPLACE INTO vec_chunks (chunk_id, embedding) VALUES (?, ?)",
                (chunk_id, blob),
            )
            count += 1
        except (OSError, ValueError) as e:
            logger.warning("Failed to upsert vector for %s: %s", chunk_id, e)
    return count


def delete_vector(conn, chunk_id: str) -> bool:
    """Delete a vector from vec_chunks. Returns True if a row was deleted."""
    try:
        cursor = conn.execute(
            "DELETE FROM vec_chunks WHERE chunk_id = ?", (chunk_id,)
        )
        return cursor.rowcount > 0
    except (OSError, ValueError) as e:
        logger.warning("Failed to delete vector for %s: %s", chunk_id, e)
        return False


def delete_vectors_batch(
    conn, chunk_ids: list[str]
) -> int:
    """Batch-delete vectors. Returns count of deleted rows."""
    if not chunk_ids:
        return 0
    deleted = 0
    for cid in chunk_ids:
        try:
            cursor = conn.execute(
                "DELETE FROM vec_chunks WHERE chunk_id = ?", (cid,)
            )
            deleted += cursor.rowcount
        except (OSError, ValueError):
            pass
    return deleted


def search_knn(
    conn,
    query_vec: list[float],
    k: int = 20,
) -> list[tuple[str, float]]:
    """
    KNN vector search via sqlite-vec.

    Returns list of (chunk_id, distance) sorted by distance (ascending).
    Distance is L2 (Euclidean) by default in vec0.
    """
    blob = serialize_f32(query_vec)
    try:
        rows = conn.execute(
            """
            SELECT chunk_id, distance
            FROM vec_chunks
            WHERE embedding MATCH ?
                AND k = ?
            ORDER BY distance
            """,
            (blob, k),
        ).fetchall()
        return [(row[0], row[1]) for row in rows]
    except (OSError, ValueError) as e:
        logger.error("KNN search failed: %s", e)
        return []


def get_vector_count(conn) -> int:
    """Count vectors in the vec_chunks table."""
    try:
        row = conn.execute("SELECT COUNT(*) as c FROM vec_chunks").fetchone()
        return row[0] if row else 0
    except (OSError, ValueError):
        return 0


def distance_to_score(distance: float) -> float:
    """Convert L2 distance to a 0-1 similarity score.

    Uses inverse formula: score = 1 / (1 + distance).
    Smaller distance → higher score.
    """
    return 1.0 / (1.0 + max(0.0, distance))
