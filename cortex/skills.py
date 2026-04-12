"""
Skill management — progressive disclosure of skill instructions.

Skills are markdown files with YAML frontmatter stored in .cortex/skills/.
Only the skill name + description are injected into the system prompt.
The agent reads full skill content on-demand via view_file when relevant.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import NamedTuple

logger = logging.getLogger(__name__)


class SkillMeta(NamedTuple):
    """Lightweight skill metadata (name + description + path)."""
    name: str
    description: str
    path: str  # Absolute path to the .md file


def parse_frontmatter(text: str) -> dict[str, str]:
    """
    Parse YAML frontmatter from a markdown file.

    Expects:
      ---
      name: my-skill
      description: Does cool things
      ---
    """
    match = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not match:
        return {}
    meta = {}
    for line in match.group(1).strip().splitlines():
        if ":" in line:
            key, _, val = line.partition(":")
            meta[key.strip()] = val.strip().strip("'\"")
    return meta


def discover_skills(skills_dir: str | Path) -> list[SkillMeta]:
    """
    Scan skills directory and extract metadata from each skill.

    Skills are subdirectories containing a SKILL.md file:
      ~/.agents/skills/
        broweruse/
          SKILL.md     ← parsed for frontmatter
          reference.md
        email_sender/
          SKILL.md

    Returns a list of SkillMeta with name, description, and path.
    """
    skills_path = Path(skills_dir)
    if not skills_path.exists():
        return []

    skills = []
    for skill_md in sorted(skills_path.glob("*/SKILL.md")):
        try:
            text = skill_md.read_text("utf-8")
            meta = parse_frontmatter(text)
            name = meta.get("name", skill_md.parent.name)
            desc = meta.get("description", "")
            skills.append(SkillMeta(name=name, description=desc, path=str(skill_md)))
        except (OSError, ValueError) as e:
            logger.warning(f"Failed to read skill {skill_md}: {e}")

    return skills


def build_skills_prompt_section(skills: list[SkillMeta]) -> str:
    """
    Build the skills section for the system prompt.

    Progressive disclosure: only injects name + description.
    The agent must use view_file to read full instructions.
    """
    if not skills:
        return ""

    lines = [
        "<skills>",
        "You have access to specialized skills that extend your capabilities.",
        "Each skill is a markdown file with detailed instructions.",
        "",
        "Available skills:",
    ]

    for s in skills:
        desc_part = f" — {s.description}" if s.description else ""
        lines.append(f"  - **{s.name}**{desc_part}")
        lines.append(f"    Path: {s.path}")

    lines.append("")
    lines.append(
        "When a skill is relevant to the current task, use the `view_file` tool "
        "to read its full instructions before proceeding. Do NOT guess skill contents."
    )
    lines.append("</skills>")

    return "\n".join(lines)
