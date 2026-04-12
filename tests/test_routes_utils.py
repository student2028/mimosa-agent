"""
Tests for routes utility functions — path validation, helpers.
"""

import pytest

from routes.skills import _validate_skill_name


class TestValidateSkillName:
    """Tests for skill name validation/sanitization."""

    def test_valid_name(self):
        assert _validate_skill_name("my-skill") == "my-skill"
        assert _validate_skill_name("coding_helper") == "coding_helper"
        assert _validate_skill_name("skill123") == "skill123"

    def test_strips_whitespace(self):
        assert _validate_skill_name("  my-skill  ") == "my-skill"

    def test_empty_name(self):
        assert _validate_skill_name("") is None
        assert _validate_skill_name("   ") is None

    def test_path_traversal(self):
        assert _validate_skill_name("../etc/passwd") is None
        assert _validate_skill_name("..") is None

    def test_slash_rejected(self):
        assert _validate_skill_name("foo/bar") is None
        assert _validate_skill_name("foo\\bar") is None

    def test_hidden_dir_rejected(self):
        assert _validate_skill_name(".hidden") is None
        assert _validate_skill_name(".git") is None
