"""Compatibility stubs for a removed prompt snapshot feature."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

def is_prompt_snapshot_enabled() -> bool:
    return False


def include_full_tools_in_snapshot() -> bool:
    return False


def resolve_snapshot_dir(checkpoint_dir: str) -> Path:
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
    _ = (messages, tools, include_tools_full)
    return {
        "schema_version": 1,
        "trajectory_id": trajectory_id,
        "cascade_id": cascade_id,
        "invocation": invocation,
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "message_role_counts": {},
        "system_messages": [],
        "tools": None,
        "tool_names": [],
    }


def write_snapshot_file(snapshot_dir: Path, payload: dict[str, Any]) -> Path | None:
    _ = (snapshot_dir, payload)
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
    _ = (
        checkpoint_dir,
        messages,
        tools,
        trajectory_id,
        cascade_id,
        invocation,
        model,
        temperature,
        max_tokens,
    )
    return None
