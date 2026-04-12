"""
Tests for cortex/system_prompt.py — System prompt construction.
"""

from cortex.system_prompt import build_system_prompt


class TestBuildSystemPrompt:
    """Tests for system prompt generation."""

    def test_returns_string_by_default(self):
        """build_system_prompt returns a non-empty string when caching is off."""
        prompt = build_system_prompt()
        assert isinstance(prompt, str)
        assert len(prompt) > 100  # Should be a substantial prompt

    def test_prompt_caching_blocks(self):
        """With use_prompt_caching, static rules are a cached text block."""
        blocks = build_system_prompt(use_prompt_caching=True)
        assert isinstance(blocks, list)
        assert blocks[0]["type"] == "text"
        assert blocks[0].get("cache_control") == {"type": "ephemeral"}
        assert len(blocks[0]["text"]) > 100
        assert "## Environment" not in blocks[0]["text"]
        assert "### Media and remote client URLs" not in blocks[0]["text"]
        assert blocks[1]["type"] == "text"
        assert "## Environment" in blocks[1]["text"]
        assert "### Media and remote client URLs" in blocks[1]["text"]
        assert len(blocks[0]["text"]) < 7000

    def test_includes_workspace(self):
        """Workspace paths appear in the prompt."""
        prompt = build_system_prompt(workspace_paths=["/home/user/project"])
        assert "/home/user/project" in prompt

    def test_includes_os_info(self):
        """OS and shell info appear in the prompt."""
        prompt = build_system_prompt(os_name="Darwin", shell="zsh")
        assert "Darwin" in prompt or "darwin" in prompt.lower()

    def test_accepts_tool_names_without_listing_them(self):
        """Tool names can be passed without duplicating the API tool list in prompt text."""
        tools = ["tool_alpha_xyz", "tool_beta_xyz", "tool_gamma_xyz"]
        prompt = build_system_prompt(tool_names=tools)
        for tool in tools:
            assert tool not in prompt

    def test_default_no_crash(self):
        """Default invocation with no args doesn't crash."""
        prompt = build_system_prompt()
        assert prompt  # non-empty

    def test_empty_workspace_list(self):
        """Empty workspace list is fine."""
        prompt = build_system_prompt(workspace_paths=[])
        assert isinstance(prompt, str)

    def test_contains_date_info(self):
        """Prompt should include current date/time info."""
        prompt = build_system_prompt()
        # Should contain year or date-related content
        import datetime
        year = str(datetime.datetime.now().year)
        assert year in prompt

    def test_multiple_workspaces(self):
        """Multiple workspace paths all appear."""
        paths = ["/path/one", "/path/two", "/path/three"]
        prompt = build_system_prompt(workspace_paths=paths)
        for p in paths:
            assert p in prompt

    def test_includes_output_efficiency(self):
        """Phase 4: Output Efficiency block is present verbatim."""
        prompt = build_system_prompt()
        assert "### Output Efficiency" in prompt
        assert "Go straight to the point" in prompt
        assert "This does not apply to code, tool calls, or data extraction" in prompt

    def test_contains_refactored_sections(self):
        """The optimized prompt keeps key behavior sections grouped."""
        prompt = build_system_prompt()
        assert "### Response Formatting" in prompt
        assert "### Specialized Behaviors" in prompt
        assert "### Verification and Recovery" in prompt

    def test_media_remote_client_urls_v1_fs(self):
        """Remote UI must use /v1/fs URLs; never only bare paths."""
        prompt = build_system_prompt()
        assert "### Media and remote client URLs" in prompt
        assert "/v1/fs" in prompt
        assert "URL-encoded" in prompt

    def test_media_example_uses_cortex_public_base_url(self, monkeypatch):
        """Optional CORTEX_PUBLIC_BASE_URL adds a concrete example without hardcoding in code."""
        monkeypatch.setenv("CORTEX_PUBLIC_BASE_URL", "http://example.test:9000")
        prompt = build_system_prompt()
        assert "http://example.test:9000/v1/fs" in prompt

    def test_public_base_url_param_overrides_env(self, monkeypatch):
        """Explicit public_base_url wins over CORTEX_PUBLIC_BASE_URL."""
        monkeypatch.setenv("CORTEX_PUBLIC_BASE_URL", "http://from-env:8000")
        prompt = build_system_prompt(public_base_url="http://from-request:9000")
        assert "http://from-request:9000/v1/fs" in prompt
        assert "from-env" not in prompt

    def test_workspace_instructions_exclude_global_sandbox_by_default(
        self, tmp_path, monkeypatch
    ):
        """Repo-local instructions are included, but global sandbox guidance is not."""
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        (workspace / "CORTEX.md").write_text("LOCAL_ONLY_INSTRUCTIONS", encoding="utf-8")

        fake_home = tmp_path / "home"
        sandbox_dir = fake_home / ".cortex" / "sandbox"
        sandbox_dir.mkdir(parents=True)
        (sandbox_dir / "CORTEX.md").write_text("GLOBAL_SANDBOX_INSTRUCTIONS", encoding="utf-8")

        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.delenv("CORTEX_INCLUDE_GLOBAL_SANDBOX_INSTRUCTIONS", raising=False)

        prompt = build_system_prompt(workspace_paths=[str(workspace)])
        assert "LOCAL_ONLY_INSTRUCTIONS" in prompt
        assert "GLOBAL_SANDBOX_INSTRUCTIONS" not in prompt

    def test_global_sandbox_can_be_opted_in(self, tmp_path, monkeypatch):
        """Global sandbox guidance is available via explicit opt-in."""
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        fake_home = tmp_path / "home"
        sandbox_dir = fake_home / ".cortex" / "sandbox"
        sandbox_dir.mkdir(parents=True)
        (sandbox_dir / "CORTEX.md").write_text("GLOBAL_SANDBOX_INSTRUCTIONS", encoding="utf-8")

        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("CORTEX_INCLUDE_GLOBAL_SANDBOX_INSTRUCTIONS", "1")

        prompt = build_system_prompt(workspace_paths=[str(workspace)])
        assert "GLOBAL_SANDBOX_INSTRUCTIONS" in prompt
