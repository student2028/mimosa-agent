"""
Optional on-disk snapshots of LLM request parameters for debugging.

Does not modify trajectory. When ``CORTEX_PROMPT_SNAPSHOT`` is enabled, each
``chat.completions`` call writes one JSON file under ``.cortex/prompt_snapshots/``
(or ``CORTEX_PROMPT_SNAPSHOT_DIR``), keyed by ``trajectory_id`` + invocation index.

Typical contents: ``model``, ``temperature``, ``max_tokens``, all ``role=system``
messages (resolved system + injected memory blocks, etc.), and tool definitions
or names (see ``CORTEX_PROMPT_SNAPSHOT_INCLUDE_TOOLS``).
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def is_prompt_snapshot_enabled() -> bool:
    v = os.environ.get("CORTEX_PROMPT_SNAPSHOT", "").strip().lower()
    return v in ("1", "true", "yes", "on")


def include_full_tools_in_snapshot() -> bool:
    v = os.environ.get("CORTEX_PROMPT_SNAPSHOT_INCLUDE_TOOLS", "1").strip().lower()
    return v not in ("0", "false", "no", "off")


def resolve_snapshot_dir(checkpoint_dir: str) -> Path:
    """
    Default: sibling of checkpoint dir ``.../checkpoints`` → ``.../prompt_snapshots``,
    else ``./.cortex/prompt_snapshots``. Override with ``CORTEX_PROMPT_SNAPSHOT_DIR``.
    """
    override = os.environ.get("CORTEX_PROMPT_SNAPSHOT_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if checkpoint_dir:
        p = Path(checkpoint_dir).expanduser().resolve()
        return p.parent / "prompt_snapshots"
    return Path(".cortex/prompt_snapshots").resolve()


def build_snapshot_payload(
    *,
    messages: list[Any],
    tools: list[dict] | None,
    trajectory_id: str | None,
    cascade_id: str | None,
    invocation: int,
    model: str,
    temperature: float | None,
    max_tokens: int | None,
    include_tools_full: bool,
) -> dict[str, Any]:
    from cortex.llm.message import Role

    system_messages = [m.to_dict() for m in messages if m.role == Role.SYSTEM]
    role_counts: dict[str, int] = {}
    for m in messages:
        r = m.role.value
        role_counts[r] = role_counts.get(r, 0) + 1

    payload: dict[str, Any] = {
        "schema_version": 1,
        "trajectory_id": trajectory_id,
        "cascade_id": cascade_id,
        "invocation": invocation,
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "message_role_counts": role_counts,
        "system_messages": system_messages,
    }

    tlist = tools if tools else []
    if include_tools_full and tlist:
        payload["tools"] = tlist
        payload["tool_names"] = [
            t.get("function", {}).get("name")
            for t in tlist
            if isinstance(t, dict) and t.get("function")
        ]
    else:
        payload["tools"] = None
        payload["tool_names"] = [
            t.get("function", {}).get("name")
            for t in tlist
            if isinstance(t, dict) and t.get("function")
        ]

    return payload


def write_snapshot_file(snapshot_dir: Path, payload: dict[str, Any]) -> Path | None:
    trajectory_id = payload.get("trajectory_id") or "unknown"
    invocation = int(payload.get("invocation") or 0)
    safe_tid = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(trajectory_id))[:128]
    ts = int(time.time() * 1000)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    path = snapshot_dir / f"{safe_tid}_{invocation:04d}_{ts}.json"
    tmp = path.with_name(path.name + f".tmp.{uuid.uuid4().hex[:10]}")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        tmp.replace(path)
        logger.debug("Wrote prompt snapshot %s", path)
        return path
    except OSError as e:
        logger.warning("Prompt snapshot write failed: %s", e)
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return None


def try_write_prompt_snapshot(
    *,
    checkpoint_dir: str,
    messages: list[Any],
    tools: list[dict] | None,
    trajectory_id: str | None,
    cascade_id: str | None,
    invocation: int,
    model: str,
    temperature: float | None,
    max_tokens: int | None,
) -> None:
    if not is_prompt_snapshot_enabled():
        return
    snapshot_dir = resolve_snapshot_dir(checkpoint_dir)
    payload = build_snapshot_payload(
        messages=messages,
        tools=tools,
        trajectory_id=trajectory_id,
        cascade_id=cascade_id,
        invocation=invocation,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        include_tools_full=include_full_tools_in_snapshot(),
    )
    write_snapshot_file(snapshot_dir, payload)
