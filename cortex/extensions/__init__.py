"""Optional extensions: MCP, skills, hooks, providers."""

from cortex.extensions.agent_registry import AgentRegistry
from cortex.extensions.hooks import detect_danger, resolve_stop_hook_path, run_stop_hook
from cortex.extensions.mcp_manager import MCPConnectionState, MCPManager, MCPToolError
from cortex.extensions.providers import init_providers, resolve_model_selection
from cortex.extensions.skills import SkillMeta, build_skills_prompt_section, discover_skills

__all__ = [
    "AgentRegistry",
    "MCPConnectionState",
    "MCPManager",
    "MCPToolError",
    "SkillMeta",
    "build_skills_prompt_section",
    "detect_danger",
    "discover_skills",
    "init_providers",
    "resolve_model_selection",
    "resolve_stop_hook_path",
    "run_stop_hook",
]
