"""
LLM output sanitizer / JSON repair.

Uses the battle-tested `json-repair` library (PyPI: json-repair)
specifically designed for LLM output. Falls back to manual repair
if the library is not available.

Key features of json-repair:
- Handles all common LLM JSON issues (trailing commas, single quotes,
  unquoted keys, comments, NaN, truncated JSON, etc.)
- Zero dependencies
- Extensively tested against real LLM output
- Much more robust than hand-written regex fixups
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

# Try to import json-repair
try:
    from json_repair import repair_json
    HAS_JSON_REPAIR = True
    logger.debug("json-repair library available")
except ImportError:
    HAS_JSON_REPAIR = False
    logger.warning("json-repair not installed, falling back to basic sanitizer")


def safe_json_loads(raw: str, fallback: Any = None) -> Any:
    """
    Parse JSON with automatic sanitization and repair.

    Strategy (3-tier fallback):
    1. Standard json.loads (fast path for well-formed JSON)
    2. json-repair library (handles 99% of LLM quirks)
    3. Return fallback value

    Usage:
        data = safe_json_loads(llm_output, fallback={})
    """
    if not raw or not isinstance(raw, str):
        return fallback

    raw = raw.strip()

    # ── Tier 1: Standard json.loads (fast path) ──
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    # ── Tier 2: json-repair library ──
    if HAS_JSON_REPAIR:
        try:
            result = repair_json(raw, return_objects=True)
            if result is not None and result != "":
                logger.debug(
                    f"JSON repaired by json-repair (input: {len(raw)} chars)"
                )
                return result
        except (ValueError, TypeError) as e:
            logger.debug(f"json-repair failed: {e}")

    # ── Tier 3: Manual fallback (if json-repair not available) ──
    if not HAS_JSON_REPAIR:
        try:
            repaired = _manual_repair(raw)
            result = json.loads(repaired)
            logger.debug("JSON parsed with manual repair fallback")
            return result
        except (json.JSONDecodeError, TypeError, ValueError):
            pass

    logger.warning(f"Failed to parse JSON: {raw[:100]}...")
    return fallback


def safe_json_loads_dict(raw: str) -> dict[str, Any]:
    """Parse JSON ensuring result is a dict. Returns {} on failure."""
    result = safe_json_loads(raw, fallback={})
    if isinstance(result, dict):
        return result
    return {}


def safe_json_loads_list(raw: str) -> list:
    """Parse JSON ensuring result is a list. Returns [] on failure."""
    result = safe_json_loads(raw, fallback=[])
    if isinstance(result, list):
        return result
    return []


# ── Manual fallback (minimal, only used if json-repair missing) ──

def _manual_repair(raw: str) -> str:
    """
    Basic JSON repair without external dependencies.
    Only used as fallback if json-repair is not installed.
    """
    import re
    s = raw.strip()

    # Strip markdown code blocks
    m = re.search(r'```(?:json|JSON)?\s*\n?(.*?)\n?\s*```', s, re.DOTALL)
    if m:
        s = m.group(1).strip()

    # Extract JSON region from surrounding text
    for start_char in ['{', '[']:
        idx = s.find(start_char)
        if idx > 0:
            s = s[idx:]
            break

    # Fix trailing commas
    s = re.sub(r',\s*([}\]])', r'\1', s)

    # Python literals
    s = re.sub(r'\bNone\b', 'null', s)
    s = re.sub(r'\bTrue\b', 'true', s)
    s = re.sub(r'\bFalse\b', 'false', s)
    s = re.sub(r'\bNaN\b', 'null', s)
    s = re.sub(r'\bInfinity\b', 'null', s)

    return s
