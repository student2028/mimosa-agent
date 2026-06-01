"""
Tests for cortex/skills.py — Skill discovery and metadata parsing.
"""

import os
import pytest
from pathlib import Path

from cortex.extensions.skills import discover_skills, SkillMeta


class TestDiscoverSkills:
    """Tests for skill directory scanning."""

    def test_empty_directory(self, tmp_path):
        """Empty dir returns no skills."""
        skills = discover_skills(tmp_path)
        assert skills == []

    def test_nonexistent_directory(self, tmp_path):
        """Non-existent dir returns no skills."""
        skills = discover_skills(tmp_path / "nonexistent")
        assert skills == []

    def test_discovers_valid_skill(self, tmp_path):
        """Discovers a skill with proper SKILL.md."""
        skill_dir = tmp_path / "my_skill"
        skill_dir.mkdir()
        skill_md = skill_dir / "SKILL.md"
        skill_md.write_text("""---
name: test_skill
description: A test skill for unit testing
---

## Instructions
Do the thing.
""")
        skills = discover_skills(tmp_path)
        assert len(skills) == 1
        assert skills[0].name == "test_skill"
        assert skills[0].description == "A test skill for unit testing"
        assert str(skill_md) in skills[0].path

    def test_multiple_skills(self, tmp_path):
        """Discovers multiple skills."""
        for i in range(3):
            d = tmp_path / f"skill_{i}"
            d.mkdir()
            (d / "SKILL.md").write_text(f"""---
name: skill_{i}
description: Skill number {i}
---
Content
""")
        skills = discover_skills(tmp_path)
        assert len(skills) == 3
        names = {s.name for s in skills}
        assert names == {"skill_0", "skill_1", "skill_2"}

    def test_missing_frontmatter(self, tmp_path):
        """Skill with no YAML frontmatter still discovered with fallback name."""
        skill_dir = tmp_path / "unnamed_skill"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text("# Just markdown, no frontmatter\n")
        skills = discover_skills(tmp_path)
        # Should use directory name as fallback
        assert len(skills) == 1
        assert skills[0].name == "unnamed_skill"

    def test_ignores_non_skill_dirs(self, tmp_path):
        """Directories without SKILL.md are ignored."""
        (tmp_path / "not_a_skill").mkdir()
        (tmp_path / "not_a_skill" / "README.md").write_text("Not a skill")
        skills = discover_skills(tmp_path)
        assert skills == []


class TestSkillMeta:
    """Tests for the SkillMeta data class."""

    def test_skill_meta_fields(self):
        meta = SkillMeta(name="test", description="desc", path="/path/to/skill.md")
        assert meta.name == "test"
        assert meta.description == "desc"
        assert meta.path == "/path/to/skill.md"
