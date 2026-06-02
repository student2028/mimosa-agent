"""Shared static-analysis helpers for dev and bug-report tools."""

from __future__ import annotations

import os
import subprocess

_EXT_TO_LANG = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".go": "go",
}


def detect_language(filepath: str, lang_hint: str = "") -> str:
    if lang_hint:
        return lang_hint.lower()
    ext = os.path.splitext(filepath)[1].lower()
    return _EXT_TO_LANG.get(ext, "python")


def compile_command(lang: str, filepath: str) -> list[str] | None:
    """Single compile/syntax-check command for a language."""
    commands = {
        "python": ["python3", "-m", "py_compile", filepath],
        "javascript": ["node", "--check", filepath],
        "typescript": ["npx", "tsc", "--noEmit", filepath],
        "go": ["go", "vet", filepath],
    }
    return commands.get(lang)


def bug_report_commands(lang: str, filepath: str) -> list[list[str]]:
    """Linter commands to try when reporting potential bugs."""
    if lang == "python":
        return [
            ["python3", "-m", "pyflakes", filepath],
            ["python3", "-m", "py_compile", filepath],
        ]
    if lang in ("javascript", "typescript"):
        return [["npx", "eslint", filepath]]
    if lang == "go":
        return [["go", "vet", filepath]]
    return []


def run_commands(cmds: list[list[str]], *, timeout: int = 30) -> list[str]:
    """Run subprocess commands and collect formatted output lines."""
    results: list[str] = []
    for cmd in cmds:
        label = " ".join(cmd[:2])
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            output = (result.stdout + result.stderr).strip()
            if output:
                results.append(f"[{label}]:\n{output}")
            elif result.returncode == 0:
                results.append(f"[{label}]: ✅ No issues found")
        except FileNotFoundError:
            results.append(f"[{cmd[0]}]: Not installed")
        except (OSError, subprocess.SubprocessError) as e:
            results.append(f"[{cmd[0]}]: Error: {e}")
    return results
