"""
Tests for cortex.prompt.modes — mode prompt guardrails.
"""

from cortex.prompt.modes import CascadeMode, get_mode_profile


class TestPromptModes:
    def test_ask_mode_is_read_only(self):
        profile = get_mode_profile(CascadeMode.ASK)
        assert "## Active Mode: Ask" in profile.system_prompt
        assert "Do not modify files or run commands" in profile.system_prompt
        assert "run_command" in profile.blocked_tools
        assert "replace_file_content" in profile.blocked_tools

    def test_plan_mode_requires_critical_files_section(self):
        profile = get_mode_profile(CascadeMode.PLAN)
        assert "## Active Mode: Plan" in profile.system_prompt
        assert "### Critical Files for Implementation" in profile.system_prompt
        assert "write_to_file" in profile.blocked_tools
        assert "replace_file_content" in profile.blocked_tools

    def test_verify_mode_requires_explicit_verdict(self):
        profile = get_mode_profile(CascadeMode.VERIFY)
        assert "## Active Mode: Verify" in profile.system_prompt
        assert "VERDICT: PASS" in profile.system_prompt
        assert "VERDICT: FAIL" in profile.system_prompt
        assert "VERDICT: PARTIAL" in profile.system_prompt
        assert "Reading code alone is **not** verification" in profile.system_prompt

    def test_bughunter_mode_demands_green_repro(self):
        profile = get_mode_profile(CascadeMode.BUGHUNTER)
        assert "## Active Mode: Bughunter" in profile.system_prompt
        assert "tests green, bug dead" in profile.system_prompt
        assert "Do not finish" in profile.system_prompt
        assert profile.blocked_tools == []

    def test_code_mode_uses_default_system_prompt(self):
        profile = get_mode_profile(CascadeMode.CODE)
        assert profile.system_prompt == ""
        assert profile.blocked_tools == []

    def test_invalid_mode_string_falls_back_to_code(self):
        profile = get_mode_profile("totally-invalid-mode")
        assert profile.system_prompt == ""
        assert profile.blocked_tools == []
