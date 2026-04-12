"""
Markdown chunker — splits text into overlapping chunks for embedding.

Ported from moltbot's chunkMarkdown() with the same semantics:
  - Respects paragraph/line boundaries
  - Configurable chunk size (in approximate characters, defaulting to ~512 tokens)
  - Overlap between chunks for context continuity
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field


@dataclass
class MemoryChunk:
    """A single text chunk from a file."""

    start_line: int  # 1-indexed
    end_line: int  # 1-indexed, inclusive
    text: str
    hash: str = ""

    def __post_init__(self) -> None:
        if not self.hash:
            self.hash = hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:16]


def chunk_markdown(
    content: str,
    *,
    max_tokens: int = 512,
    overlap_tokens: int = 50,
    chars_per_token: int = 4,
) -> list[MemoryChunk]:
    """
    Split markdown content into overlapping chunks.

    Args:
        content: Raw text content
        max_tokens: Maximum tokens per chunk (approximate)
        overlap_tokens: Overlap tokens between consecutive chunks
        chars_per_token: Approximate characters per token (4 for English, 2 for CJK)

    Returns:
        List of MemoryChunk with line numbers and hashed content
    """
    lines = content.split("\n")
    if not lines:
        return []

    max_chars = max(32, max_tokens * chars_per_token)
    overlap_chars = max(0, overlap_tokens * chars_per_token)

    chunks: list[MemoryChunk] = []
    current: list[tuple[str, int]] = []  # (line_text, 1-indexed line_no)
    current_chars = 0

    def flush() -> None:
        nonlocal current, current_chars
        if not current:
            return
        text = "\n".join(line for line, _ in current)
        start_line = current[0][1]
        end_line = current[-1][1]
        chunks.append(MemoryChunk(
            start_line=start_line,
            end_line=end_line,
            text=text,
        ))

    def carry_overlap() -> None:
        nonlocal current, current_chars
        if overlap_chars <= 0 or not current:
            current = []
            current_chars = 0
            return
        acc = 0
        kept: list[tuple[str, int]] = []
        for i in range(len(current) - 1, -1, -1):
            line_text, line_no = current[i]
            acc += len(line_text) + 1
            kept.insert(0, (line_text, line_no))
            if acc >= overlap_chars:
                break
        current = kept
        current_chars = sum(len(line) + 1 for line, _ in kept)

    for i, line in enumerate(lines):
        line_no = i + 1

        # Handle extremely long lines by splitting them
        if len(line) > max_chars:
            segments = [line[start:start + max_chars] for start in range(0, len(line), max_chars)]
        else:
            segments = [line]

        for segment in segments:
            segment_size = len(segment) + 1
            if current_chars + segment_size > max_chars and current:
                flush()
                carry_overlap()
            current.append((segment, line_no))
            current_chars += segment_size

    flush()
    return chunks


def chunk_plain_text(
    content: str,
    *,
    max_tokens: int = 512,
    overlap_tokens: int = 50,
) -> list[MemoryChunk]:
    """Chunk plain text (non-markdown). Same algorithm, just with larger token estimate."""
    return chunk_markdown(content, max_tokens=max_tokens, overlap_tokens=overlap_tokens)


def extract_title_from_markdown(content: str) -> str:
    """Extract H1 title from markdown content, or use first non-empty line."""
    for line in content.split("\n")[:10]:
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    for line in content.split("\n")[:5]:
        stripped = line.strip()
        if stripped:
            return stripped[:80]
    return "Untitled"


def detect_cjk_ratio(text: str) -> float:
    """Estimate the ratio of CJK characters in text (for token estimation)."""
    if not text:
        return 0.0
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff"
                    or "\u3040" <= ch <= "\u30ff"
                    or "\uac00" <= ch <= "\ud7af")
    return cjk_count / len(text)


def estimate_tokens(text: str) -> int:
    """Rough token count estimate. CJK ~1.5 chars/token, English ~4 chars/token."""
    cjk_ratio = detect_cjk_ratio(text)
    chars_per_token = 1.5 * cjk_ratio + 4.0 * (1 - cjk_ratio)
    return max(1, int(len(text) / chars_per_token))
