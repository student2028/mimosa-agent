"""
Core Memory — always-in-context, agent-editable memory blocks.

Inspired by Letta/MemGPT's Core Memory design. Unlike Archival Memory
(which is searched on-demand), Core Memory is a small persistent notepad
that is ALWAYS injected into the system prompt.

The agent can edit Core Memory via tools:
  - core_memory_append(label, content)
  - core_memory_replace(label, old_content, new_content)

Storage: .cortex/core_memory.json
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any


def atomic_write_json(path: str, data: Any) -> None:
    """Write JSON atomically via tmp-rename to avoid partial writes."""
    import tempfile
    dir_name = os.path.dirname(path) or "."
    os.makedirs(dir_name, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=dir_name, suffix=".tmp", delete=False, encoding="utf-8") as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2)
        tmp_path = tmp.name
    os.replace(tmp_path, path)

logger = logging.getLogger(__name__)

# Default block definitions
DEFAULT_BLOCKS = {
    "human": "",   # Facts about the user
    "project": "", # Facts about the current project
}

# Maximum characters per block
BLOCK_CHAR_LIMIT = 2000


class CoreMemory:
    """
    Small, always-visible memory blocks that the Agent maintains.

    Implements Letta/MemGPT's Core Memory: a tiny, compressed representation
    of essential facts that is always present in the LLM's context window.
    The agent can self-edit these blocks to keep them current and concise.
    """

    def __init__(self, storage_path: str | None = None) -> None:
        self._lock = threading.RLock()
        self._blocks: dict[str, str] = dict(DEFAULT_BLOCKS)
        self._block_revisions: dict[str, int] = {label: 0 for label in DEFAULT_BLOCKS}
        self._storage_path = storage_path

        if self._storage_path:
            self.load()

    # ── Read ──

    def get_block(self, label: str) -> str | None:
        """Get content of a specific block."""
        with self._lock:
            if label not in self._blocks:
                return None
            return self._blocks[label]

    def get_all_blocks(self) -> dict[str, str]:
        """Get all blocks as a dict copy."""
        with self._lock:
            return dict(self._blocks)

    def get_block_revision(self, label: str) -> int | None:
        """Get the optimistic-concurrency revision for a block."""
        with self._lock:
            if label not in self._blocks:
                return None
            return self._block_revisions[label]

    def get_snapshot(self, label: str) -> tuple[str | None, int | None]:
        """Return (content, revision) for one block."""
        with self._lock:
            if label not in self._blocks:
                return None, None
            return self._blocks[label], self._block_revisions[label]

    # ── Write ──

    def append(self, label: str, content: str) -> str:
        """
        Append content to a block. Auto-saves.

        Returns the new full block content.
        Raises ValueError if block doesn't exist or would exceed limit.
        """
        with self._lock:
            if label not in self._blocks:
                raise ValueError(
                    f"Unknown block '{label}'. Available: {list(self._blocks.keys())}"
                )

            current = self._blocks[label]
            separator = "\n" if current else ""
            new_content = current + separator + content

            if len(new_content) > BLOCK_CHAR_LIMIT:
                raise ValueError(
                    f"Block '{label}' would exceed {BLOCK_CHAR_LIMIT} char limit "
                    f"({len(new_content)} chars). Please use core_memory_replace "
                    f"to condense existing content first."
                )

            self._blocks[label] = new_content
            self._block_revisions[label] += 1
            self._save()
            logger.info(f"Core memory [{label}] appended: {content[:50]}...")
            return new_content

    def replace(
        self,
        label: str,
        old_content: str,
        new_content: str,
        expected_revision: int | None = None,
    ) -> str:
        """
        Replace specific content within a block. Auto-saves.

        Returns the new full block content.
        Raises ValueError if block doesn't exist, revision is stale, or
        old_content is not found.
        """
        with self._lock:
            if label not in self._blocks:
                raise ValueError(
                    f"Unknown block '{label}'. Available: {list(self._blocks.keys())}"
                )

            current = self._blocks[label]
            current_revision = self._block_revisions[label]
            if expected_revision is not None and expected_revision != current_revision:
                raise ValueError(
                    f"Revision mismatch for block '{label}': expected "
                    f"{expected_revision}, current {current_revision}. "
                    "Refresh the block before retrying."
                )
            if old_content not in current:
                span = self._find_normalized_span(current, old_content)
                if span is not None:
                    old_content = span
                else:
                    raise ValueError(
                        f"Content to replace not found in block '{label}'. "
                        f"Current content:\n{current}"
                    )

            updated = current.replace(old_content, new_content, 1)

            if len(updated) > BLOCK_CHAR_LIMIT:
                raise ValueError(
                    f"Block '{label}' would exceed {BLOCK_CHAR_LIMIT} char limit "
                    f"after replacement ({len(updated)} chars)."
                )

            self._blocks[label] = updated
            self._block_revisions[label] += 1
            self._save()
            logger.info(f"Core memory [{label}] replaced content")
            return updated

    @staticmethod
    def _find_normalized_span(haystack: str, needle: str) -> str | None:
        """Find the original substring in *haystack* that matches *needle* after
        whitespace normalization (collapse runs of whitespace to single space).
        Returns the original (un-normalized) substring, or None."""
        norm_needle = " ".join(needle.split())
        if not norm_needle:
            return None
        # Build a mapping: for each char in the normalized haystack, record its
        # position in the original haystack.
        norm_chars: list[str] = []
        norm_to_orig: list[int] = []
        prev_was_space = True
        for i, ch in enumerate(haystack):
            if ch in (" ", "\t", "\n", "\r"):
                if not prev_was_space and norm_chars:
                    norm_chars.append(" ")
                    norm_to_orig.append(i)
                prev_was_space = True
            else:
                norm_chars.append(ch)
                norm_to_orig.append(i)
                prev_was_space = False
        norm_haystack = "".join(norm_chars).rstrip()
        idx = norm_haystack.find(norm_needle)
        if idx == -1:
            return None
        orig_start = norm_to_orig[idx]
        end_idx = idx + len(norm_needle) - 1
        orig_end = norm_to_orig[end_idx] + 1
        return haystack[orig_start:orig_end]

    # ── Rendering ──

    def render(self) -> str:
        """
        Render core memory for injection into the system prompt.

        Returns empty string if all blocks are empty.
        """
        with self._lock:
            lines: list[str] = []
            for label, content in self._blocks.items():
                if content.strip():
                    lines.append(f"[{label}]\n{content.strip()}")

            if not lines:
                return ""

            return "<core_memory>\n" + "\n\n".join(lines) + "\n</core_memory>"

    def block_stats(self) -> dict[str, dict[str, Any]]:
        """Get size stats for each block (for debugging/display)."""
        with self._lock:
            return {
                label: {
                    "length": len(content),
                    "limit": BLOCK_CHAR_LIMIT,
                    "usage_pct": round(len(content) / BLOCK_CHAR_LIMIT * 100, 1),
                }
                for label, content in self._blocks.items()
            }

    # ── Persistence ──

    def _save(self) -> None:
        """Save core memory to disk."""
        if not self._storage_path:
            return
        try:
            atomic_write_json(
                self._storage_path,
                {
                    "version": 2,
                    "blocks": self._blocks,
                    "block_revisions": self._block_revisions,
                },
            )
        except OSError as e:
            logger.error(f"Failed to save core memory: {e}")

    def load(self) -> None:
        """Load core memory from disk."""
        if not self._storage_path or not os.path.exists(self._storage_path):
            return
        try:
            with open(self._storage_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                if "blocks" in data:
                    raw_blocks = data.get("blocks", {})
                    raw_revisions = data.get("block_revisions", {})
                else:
                    # Backward compatibility with the legacy flat JSON format.
                    raw_blocks = data
                    raw_revisions = {}

                for label in DEFAULT_BLOCKS:
                    if label in raw_blocks:
                        self._blocks[label] = raw_blocks[label]
                    self._block_revisions[label] = int(raw_revisions.get(label, 0))

                unknown = set(raw_blocks.keys()) - set(DEFAULT_BLOCKS.keys())
                if unknown:
                    logger.warning(f"Ignored unknown core memory blocks: {unknown}")
                logger.info(f"Loaded core memory from {self._storage_path}")
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"Failed to load core memory: {e}")

    def save(self) -> None:
        """Public save method."""
        with self._lock:
            self._save()
