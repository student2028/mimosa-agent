#!/usr/bin/env python3
"""Format raw system_prompt.txt into readable Markdown with TOC and section breaks."""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: format_system_prompt_md.py <input.txt> <output.md>", file=sys.stderr)
        return 2
    src = Path(sys.argv[1]).read_text(encoding="utf-8")
    out_path = Path(sys.argv[2])

    lines = src.splitlines()
    toc: list[str] = []
    for line in lines:
        if line.startswith("## ") and not line.startswith("###"):
            title = line[3:].strip()
            toc.append(f"- {title}")

    parts: list[str] = [
        "# Resolved system prompt（快照整理版）",
        "",
        "> 由 `scripts/format_system_prompt_md.py` 从 `system_prompt.txt` 生成，便于阅读；**不**含 API 的 `tools` 字段。",
        "",
        "## 目录",
        "",
        *toc,
        "",
        "---",
        "",
    ]

    # Intro: lines until first ##
    i = 0
    intro_lines: list[str] = []
    while i < len(lines) and not lines[i].startswith("## "):
        intro_lines.append(lines[i])
        i += 1
    if intro_lines:
        parts.append("## 开篇说明")
        parts.append("")
        parts.extend(intro_lines)
        parts.append("")
        parts.append("---")
        parts.append("")

    # Rest: insert --- before each ## (top-level only)
    buf: list[str] = []
    first_section = True
    while i < len(lines):
        line = lines[i]
        if line.startswith("## ") and not line.startswith("###"):
            if not first_section:
                buf.append("")
                buf.append("---")
                buf.append("")
            first_section = False
        buf.append(line)
        i += 1

    parts.extend(buf)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts) + "\n", encoding="utf-8")
    print(out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
