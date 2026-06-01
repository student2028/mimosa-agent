"""Shared grep utilities for workspace search tools."""

from __future__ import annotations

import subprocess

SOURCE_GLOB_INCLUDES = (
    "--include=*.py",
    "--include=*.js",
    "--include=*.ts",
    "--include=*.jsx",
    "--include=*.tsx",
    "--include=*.go",
    "--include=*.rs",
    "--include=*.java",
    "--include=*.c",
    "--include=*.cpp",
    "--include=*.h",
)


def run_grep(
    pattern: str,
    search_path: str,
    *,
    word_match: bool = False,
    max_matches: int | None = None,
    timeout: float = 15,
) -> subprocess.CompletedProcess[str]:
    """Run grep over source files under search_path."""
    cmd = ["grep", "-rn", *SOURCE_GLOB_INCLUDES]
    if word_match:
        cmd.append("-w")
    if max_matches is not None:
        cmd.extend(["-m", str(max_matches)])
    cmd.extend([pattern, search_path])
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
