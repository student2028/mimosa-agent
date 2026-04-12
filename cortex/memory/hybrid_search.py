"""
Hybrid search — combines sqlite-vec KNN + FTS5 keyword search.

Pipeline:
  1. Vector search: sqlite-vec KNN (L2 distance → score)
  2. Keyword search: FTS5 BM25 ranking
  3. Score fusion: weighted combination
  4. MMR (Maximal Marginal Relevance): diversify results
  5. Temporal decay: prefer recent documents
"""

from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass
from typing import Any

from cortex.memory.vectorstore import search_knn, distance_to_score

logger = logging.getLogger(__name__)

# ── Defaults ──
DEFAULT_VECTOR_WEIGHT = 0.7
DEFAULT_TEXT_WEIGHT = 0.3
DEFAULT_MMR_LAMBDA = 0.7
DEFAULT_DECAY_HALF_LIFE_DAYS = 30
DEFAULT_MAX_RESULTS = 10
DEFAULT_MIN_SCORE = 0.25
SNIPPET_MAX_CHARS = 700
LATIN_TOKEN_PATTERN = re.compile(r"[a-z0-9_/-]{2,}")
LATIN_STOPWORDS = {
    "a", "an", "and", "are", "do", "for", "has", "in", "is",
    "of", "on", "or", "the", "to", "we", "what", "where",
}
QUERY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "schema": ("schemas", "contract", "contracts", "spec", "specs", "definition", "definitions"),
    "schemas": ("schema", "contract", "contracts", "spec", "specs", "definition", "definitions"),
    "contract": ("contracts", "schema", "schemas", "spec", "specs", "api"),
    "contracts": ("contract", "schema", "schemas", "spec", "specs", "api"),
    "spec": ("specs", "schema", "schemas", "contract", "contracts", "api"),
    "specs": ("spec", "schema", "schemas", "contract", "contracts", "api"),
    "interface": ("interfaces", "definition", "definitions", "schema", "schemas", "api"),
    "interfaces": ("interface", "definition", "definitions", "schema", "schemas", "api"),
    "definition": ("definitions", "interface", "interfaces", "schema", "schemas", "spec", "specs"),
    "definitions": ("definition", "interface", "interfaces", "schema", "schemas", "spec", "specs"),
    "model": ("models", "schema", "schemas", "definition", "definitions"),
    "models": ("model", "schema", "schemas", "definition", "definitions"),
    "folder": ("directory", "path"),
    "directory": ("folder", "path"),
    "path": ("folder", "directory"),
    "stored": ("store", "kept", "keep"),
    "store": ("stored", "kept", "keep"),
    "kept": ("stored", "store", "keep"),
    "file": ("files",),
    "files": ("file",),
    "recall": ("recalled", "retrieve", "retrieval", "activate", "activation"),
    "recalled": ("recall", "retrieve", "retrieval", "activate", "activation"),
    "retrieve": ("recall", "recalled", "retrieval", "activate"),
    "retrieval": ("recall", "recalled", "retrieve", "activate"),
    "validation": ("verify", "verification", "testing", "tests", "real"),
    "experience": ("ux", "usability"),
    "usability": ("experience", "ux"),
    "reason": ("why", "cause", "root"),
    "cause": ("reason", "root"),
}
CJK_QUERY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "接口": ("interface", "interfaces", "api", "contract", "schema"),
    "定义": ("definition", "definitions", "schema", "spec"),
    "协议": ("contract", "contracts", "api", "schema"),
    "模型": ("model", "models", "schema"),
    "目录": ("directory", "folder", "path"),
    "路径": ("path", "directory", "folder"),
    "位置": ("path", "location", "directory"),
    "请求": ("request",),
    "响应": ("response",),
    "记忆": ("memory", "recall", "retrieval"),
    "召回": ("recall", "retrieve", "retrieval"),
    "调用": ("activate", "activation", "recall"),
    "实际": ("real", "validation", "testing"),
    "真实": ("real", "validation", "testing"),
    "验证": ("validation", "verify", "testing"),
    "体验": ("experience", "ux", "usability"),
    "用户体验": ("experience", "ux", "usability"),
    "长期记忆": ("long", "term", "memory", "experience"),
    "原因": ("reason", "cause", "root"),
    "为什么": ("reason", "cause", "why"),
    "意图": ("intent",),
    "问题": ("question", "questions"),
}


@dataclass
class SearchResult:
    """A single search result from hybrid search."""

    chunk_id: str
    path: str
    source: str
    start_line: int
    end_line: int
    score: float
    snippet: str
    vector_score: float = 0.0
    text_score: float = 0.0


def search_vector(
    conn,
    query_vec: list[float],
    *,
    limit: int = 50,
    source_filter: str | None = None,
) -> list[SearchResult]:
    """
    Vector search via sqlite-vec KNN.

    Uses the vec_chunks virtual table for efficient nearest-neighbor search,
    then joins with chunks table for metadata.
    """
    # KNN search via sqlite-vec
    knn_results = search_knn(conn, query_vec, k=limit)
    if not knn_results:
        return []

    chunk_ids = [cid for cid, dist in knn_results]
    if not chunk_ids:
        return []

    placeholders = ",".join("?" * len(chunk_ids))
    sql = f"SELECT id, path, source, start_line, end_line, text FROM chunks WHERE id IN ({placeholders})"
    params: list[Any] = list(chunk_ids)

    if source_filter:
        sql += " AND source = ?"
        params.append(source_filter)

    rows = conn.execute(sql, params).fetchall()
    row_map = {r["id"]: r for r in rows}

    results: list[SearchResult] = []
    for chunk_id, distance in knn_results:
        row = row_map.get(chunk_id)
        if not row:
            continue

        score = distance_to_score(distance)
        snippet = row["text"][:SNIPPET_MAX_CHARS]
        results.append(
            SearchResult(
                chunk_id=chunk_id,
                path=row["path"],
                source=row["source"],
                start_line=row["start_line"],
                end_line=row["end_line"],
                score=score,
                snippet=snippet,
                vector_score=score,
            )
        )

    results.sort(key=lambda r: r.score, reverse=True)
    return results[:limit]


def search_keyword(
    conn,
    query: str,
    *,
    limit: int = 50,
    source_filter: str | None = None,
) -> list[SearchResult]:
    """
    Keyword search using FTS5 BM25 ranking.

    Returns results sorted by BM25 relevance score.
    """
    fts_query = _build_fts_query(query)
    if not fts_query:
        return []

    sql = """
        SELECT
            f.id, f.path, f.source, f.start_line, f.end_line,
            snippet(chunks_fts, 0, '', '', '...', 64) as snippet,
            rank
        FROM chunks_fts f
        WHERE chunks_fts MATCH ?
    """
    params: list[str] = [fts_query]
    if source_filter:
        sql += " AND f.source = ?"
        params.append(source_filter)
    sql += " ORDER BY rank LIMIT ?"
    params.append(str(limit))

    try:
        rows = conn.execute(sql, params).fetchall()
    except (OSError, ValueError) as e:
        logger.warning("FTS5 search failed: %s", e)
        return []

    results: list[SearchResult] = []
    for row in rows:
        # FTS5 rank is negative (lower = more relevant), convert to 0-1 score
        bm25_score = _bm25_rank_to_score(row["rank"])
        results.append(
            SearchResult(
                chunk_id=row["id"],
                path=row["path"],
                source=row["source"],
                start_line=row["start_line"],
                end_line=row["end_line"],
                score=bm25_score,
                snippet=row["snippet"][:SNIPPET_MAX_CHARS],
                text_score=bm25_score,
            )
        )

    return results


def merge_hybrid_results(
    *,
    vector_results: list[SearchResult],
    keyword_results: list[SearchResult],
    vector_weight: float = DEFAULT_VECTOR_WEIGHT,
    text_weight: float = DEFAULT_TEXT_WEIGHT,
    mmr_lambda: float = DEFAULT_MMR_LAMBDA,
    temporal_decay_half_life_days: float = DEFAULT_DECAY_HALF_LIFE_DAYS,
    apply_mmr: bool = True,
) -> list[SearchResult]:
    """
    Merge vector and keyword results using weighted score fusion.

    1. Normalize scores within each result set
    2. Fuse scores: combined = vector_weight * v_score + text_weight * t_score
    3. Apply MMR for diversity (optional)
    """
    # Build a map of all unique results by chunk_id
    merged: dict[str, SearchResult] = {}

    for r in vector_results:
        key = r.chunk_id
        if key not in merged:
            merged[key] = SearchResult(
                chunk_id=r.chunk_id,
                path=r.path,
                source=r.source,
                start_line=r.start_line,
                end_line=r.end_line,
                score=0.0,
                snippet=r.snippet,
                vector_score=r.vector_score,
            )
        else:
            merged[key].vector_score = max(merged[key].vector_score, r.vector_score)

    for r in keyword_results:
        key = r.chunk_id
        if key not in merged:
            merged[key] = SearchResult(
                chunk_id=r.chunk_id,
                path=r.path,
                source=r.source,
                start_line=r.start_line,
                end_line=r.end_line,
                score=0.0,
                snippet=r.snippet,
                text_score=r.text_score,
            )
        else:
            merged[key].text_score = max(merged[key].text_score, r.text_score)

    # Compute fused score
    for result in merged.values():
        result.score = (
            vector_weight * result.vector_score + text_weight * result.text_score
        )

    # Sort by fused score
    results = sorted(merged.values(), key=lambda r: r.score, reverse=True)

    # Apply MMR for diversity (optional)
    if apply_mmr and len(results) > 1:
        results = _apply_mmr(results, mmr_lambda)

    return results


def _apply_mmr(
    results: list[SearchResult],
    lambda_param: float = DEFAULT_MMR_LAMBDA,
) -> list[SearchResult]:
    """
    Maximal Marginal Relevance — rerank to balance relevance and diversity.

    Greedily selects results that are both relevant (high score) and
    different from already-selected results (low similarity to selected snippets).
    """
    if len(results) <= 1:
        return results

    selected: list[SearchResult] = [results[0]]
    remaining = list(results[1:])

    while remaining:
        best_idx = -1
        best_mmr = -float("inf")

        for i, candidate in enumerate(remaining):
            # Relevance term
            relevance = candidate.score

            # Diversity term: max similarity to any selected result
            max_sim = max(
                _text_similarity(candidate.snippet, s.snippet) for s in selected
            )

            # MMR score
            mmr_score = lambda_param * relevance - (1 - lambda_param) * max_sim
            if mmr_score > best_mmr:
                best_mmr = mmr_score
                best_idx = i

        if best_idx >= 0:
            selected.append(remaining.pop(best_idx))
        else:
            break

    return selected


def _text_similarity(a: str, b: str) -> float:
    """Quick text similarity using Jaccard coefficient on word sets."""
    if not a or not b:
        return 0.0
    words_a = set(a.lower().split())
    words_b = set(b.lower().split())
    if not words_a or not words_b:
        return 0.0
    intersection = len(words_a & words_b)
    union = len(words_a | words_b)
    return intersection / union if union > 0 else 0.0


def apply_temporal_decay(
    results: list[SearchResult],
    conn,
    half_life_days: float = DEFAULT_DECAY_HALF_LIFE_DAYS,
) -> list[SearchResult]:
    """
    Apply temporal decay to scores — prefer recently modified files.

    Score *= 2^(-age_days / half_life_days)
    """
    if not results or half_life_days <= 0:
        return results

    now = time.time()

    # Batch fetch mtimes to avoid N+1 queries
    unique_paths = list({r.path for r in results})
    mtime_map: dict[str, float] = {}
    if unique_paths:
        placeholders = ",".join("?" * len(unique_paths))
        rows = conn.execute(
            f"SELECT path, mtime FROM files WHERE path IN ({placeholders})",
            unique_paths,
        ).fetchall()
        for row in rows:
            mtime_map[row["path"]] = row["mtime"]

    for result in results:
        mtime = mtime_map.get(result.path)
        if mtime:
            age_seconds = max(0, now - mtime)
            age_days = age_seconds / 86400.0
            decay = 2.0 ** (-age_days / half_life_days)
            result.score *= decay

    results.sort(key=lambda r: r.score, reverse=True)
    return results


def _build_fts_query(raw: str) -> str | None:
    """
    Build an FTS5 query from raw input text.

    Handles CJK characters by splitting into individual chars (since FTS5
    unicode61 tokenizer treats each CJK char as a separate token).
    Latin words are kept intact.
    """
    cleaned = raw.strip()
    if not cleaned:
        return None

    # Detect CJK characters
    cjk_pattern = re.compile(r'[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]')
    has_cjk = bool(cjk_pattern.search(cleaned))

    if has_cjk:
        tokens = _build_cjk_query_tokens(cleaned, limit=15)
        if not tokens:
            return None
        # Use OR to match any token, limit to 15
        return " OR ".join(f'"{t}"' for t in tokens)
    else:
        words = _expanded_latin_tokens(cleaned)
        if not words:
            return None
        return " OR ".join(f'"{w}"' for w in words[:15])


def build_query_terms(raw: str) -> list[str]:
    cleaned = raw.strip()
    if not cleaned:
        return []
    cjk_pattern = re.compile(r'[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]')
    if cjk_pattern.search(cleaned):
        return _build_cjk_query_tokens(cleaned, limit=20)
    return _expanded_latin_tokens(cleaned)[:20]


def _build_cjk_query_tokens(raw: str, *, limit: int) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(token: str) -> None:
        token = token.strip().lower()
        if not token or token in seen:
            return
        seen.add(token)
        tokens.append(token)

    for token in _expanded_cjk_terms(raw):
        _add(token)
    for token in re.findall(r'[a-zA-Z0-9_/-]{2,}', raw):
        _add(token)
    cjk_pattern = re.compile(r'[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]')
    for ch in raw:
        if cjk_pattern.match(ch):
            _add(ch)

    return tokens[:limit]


def _expanded_latin_tokens(raw: str) -> list[str]:
    base_tokens = [
        token for token in LATIN_TOKEN_PATTERN.findall(raw.lower())
        if token not in LATIN_STOPWORDS
    ]
    if not base_tokens:
        return []

    expanded: list[str] = []
    seen: set[str] = set()

    def _add(token: str) -> None:
        if len(token) < 2 or token in seen:
            return
        seen.add(token)
        expanded.append(token)

    for token in base_tokens:
        _add(token)
        if token.endswith("ies") and len(token) > 4:
            _add(token[:-3] + "y")
        elif token.endswith("s") and len(token) > 3:
            _add(token[:-1])
        else:
            _add(token + "s")
        for synonym in QUERY_SYNONYMS.get(token, ()):
            _add(synonym)

    return expanded[:15]


def _expanded_cjk_terms(raw: str) -> list[str]:
    expanded: list[str] = []
    seen: set[str] = set()
    for phrase, synonyms in CJK_QUERY_SYNONYMS.items():
        if phrase not in raw:
            continue
        for synonym in synonyms:
            if synonym in seen:
                continue
            seen.add(synonym)
            expanded.append(synonym)
    return expanded[:15]


def _bm25_rank_to_score(rank: float) -> float:
    """Convert FTS5 rank (negative, lower=better) to 0-1 score."""
    if rank >= 0:
        return 0.0
    # FTS5 rank is typically -0.1 to -50+
    # Map to 0-1 using sigmoid-like function
    return 1.0 / (1.0 + math.exp(rank + 1))
