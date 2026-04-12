"""
Agent Profile Registry — wraps the existing AGENT_PROFILES_FILE.

Does NOT create a separate storage. Instead, reads/writes the same JSON file
that server.py already manages. Provides matching logic so the Scheduler
can find the right agent for a work item based on tags.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class AgentRegistry:
    """Wraps an existing agent_profiles.json file with matching logic.

    This is intentionally thin — it delegates persistence to the same
    file that server.py's _load_agent_profiles / _save_agent_profiles use.
    """

    def __init__(self, profiles_file: str | Path | None = None) -> None:
        self._file = Path(profiles_file).expanduser() if profiles_file else None

    def _load(self) -> list[dict[str, Any]]:
        """Load profiles from the JSON file."""
        if self._file is None or not self._file.exists():
            return []
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
            return raw if isinstance(raw, list) else []
        except (OSError, json.JSONDecodeError, KeyError) as exc:
            logger.warning("AgentRegistry load failed: %s", exc)
            return []

    def _save(self, profiles: list[dict[str, Any]]) -> None:
        """Save profiles back to the JSON file."""
        if self._file is None:
            return
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(self._file.suffix + ".tmp")
        tmp.write_text(
            json.dumps(profiles, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self._file)

    # ── Query ──

    def list_profiles(self) -> list[dict[str, Any]]:
        return self._load()

    def get(self, agent_id: str) -> dict[str, Any] | None:
        for p in self._load():
            if p.get("agent_id") == agent_id:
                return p
        return None

    def find_by_name(self, name: str) -> dict[str, Any] | None:
        name_lower = name.strip().lower()
        for p in self._load():
            if str(p.get("name", "")).strip().lower() == name_lower:
                return p
        return None

    def find_by_tag(self, tag: str) -> list[dict[str, Any]]:
        """Return profiles that have the given tag."""
        tag_lower = tag.strip().lower()
        return [
            p for p in self._load()
            if tag_lower in {str(t).lower() for t in (p.get("tags") or [])}
        ]

    @property
    def count(self) -> int:
        return len(self._load())

    # ── Matching ──

    def match_work_item_tags(self, tags: list[str]) -> dict[str, Any] | None:
        """Find the best profile for the given work item tags.

        Uses tag overlap (Jaccard-like) scoring. Returns None if no match.
        """
        if not tags:
            return None
        query_tags = {t.lower().strip() for t in tags if t.strip()}
        if not query_tags:
            return None

        best: dict[str, Any] | None = None
        best_score = 0.0

        for profile in self._load():
            profile_tags = {str(t).lower().strip() for t in (profile.get("tags") or []) if str(t).strip()}
            if not profile_tags:
                continue
            overlap = len(query_tags & profile_tags)
            if overlap == 0:
                continue
            score = overlap / max(len(query_tags), len(profile_tags))
            if score > best_score:
                best_score = score
                best = profile

        return best

    def first_available(self) -> dict[str, Any] | None:
        """Return the first profile, or None if registry is empty."""
        profiles = self._load()
        return profiles[0] if profiles else None
