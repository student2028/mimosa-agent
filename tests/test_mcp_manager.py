"""
Tests for cortex/mcp_manager.py — MCP server configuration and tool management.
"""

import json
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock

from cortex.extensions.mcp_manager import MCPManager


class TestMCPManagerInit:
    """Tests for MCPManager initialization."""

    def test_create_with_dir(self, tmp_path):
        """MCPManager can be created with a custom config dir."""
        mgr = MCPManager(config_dir=str(tmp_path))
        assert str(tmp_path) in str(mgr.config_path)

    def test_default_init(self):
        """Default init doesn't crash."""
        mgr = MCPManager()
        assert isinstance(mgr, MCPManager)
        assert mgr.config_path  # has a path


class TestMCPConfig:
    """Tests for config loading and saving."""

    def test_load_empty_config(self, tmp_path):
        """No config file → empty config."""
        mgr = MCPManager(config_dir=str(tmp_path))
        config = mgr.load_config()
        assert isinstance(config, dict)

    def test_save_and_load_config(self, tmp_path):
        """Round-trip save/load preserves data."""
        mgr = MCPManager(config_dir=str(tmp_path))
        test_config = {
            "mcpServers": {
                "test_server": {
                    "command": "node",
                    "args": ["server.js"],
                }
            }
        }
        mgr.save_config(test_config)
        loaded = mgr.load_config()
        assert "mcpServers" in loaded
        assert "test_server" in loaded["mcpServers"]

    def test_get_config(self, tmp_path):
        """get_config returns dict."""
        mgr = MCPManager(config_dir=str(tmp_path))
        config = mgr.get_config()
        assert isinstance(config, dict)

    def test_load_prefers_mcp_json_over_legacy(self, tmp_path):
        """When both files exist, ``mcp.json`` is read first."""
        (tmp_path / "mcp_config.json").write_text(
            '{"mcpServers": {"legacy": {"command": "false"}}}', encoding="utf-8"
        )
        (tmp_path / "mcp.json").write_text(
            '{"mcpServers": {"primary": {"command": "true"}}}', encoding="utf-8"
        )
        mgr = MCPManager(config_dir=str(tmp_path))
        mgr.load_config()
        assert "primary" in mgr.get_config()["mcpServers"]
        assert "legacy" not in mgr.get_config()["mcpServers"]

    def test_save_writes_mcp_json(self, tmp_path):
        """save_config writes to ``mcp.json``."""
        mgr = MCPManager(config_dir=str(tmp_path))
        mgr.save_config({"mcpServers": {"x": {"command": "echo"}}})
        assert (tmp_path / "mcp.json").is_file()
        data = json.loads((tmp_path / "mcp.json").read_text("utf-8"))
        assert data["mcpServers"]["x"]["command"] == "echo"


class TestMCPToolDiscovery:
    """Tests for tool listing."""

    def test_get_all_tools_empty(self, tmp_path):
        """No connected servers → empty tool list."""
        mgr = MCPManager(config_dir=str(tmp_path))
        tools = mgr.get_all_tools()
        assert isinstance(tools, list)
        assert len(tools) == 0

    def test_get_server_states(self, tmp_path):
        """Server states returns list."""
        mgr = MCPManager(config_dir=str(tmp_path))
        states = mgr.get_server_states()
        assert isinstance(states, list)


class TestMCPRegistration:
    """Tests for tool registry integration."""

    def test_register_tools_empty(self, tmp_path):
        """Registering with no connected servers adds 0 tools."""
        mgr = MCPManager(config_dir=str(tmp_path))
        registry = MagicMock()
        count = mgr.register_tools_to_registry(registry)
        assert count == 0
