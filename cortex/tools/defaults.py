"""Default Cortex tool bundle.

This module owns the built-in tool registry composition. The execution engine
should not need to know every concrete tool class; it only asks this module to
populate a ToolRegistry.

Package layout:
  fs/       — view, write, list, find
  memory/   — core + vector memory tools
  cmd/      — run_command, command_status, terminal
  extra/    — deploy, workspace, skills (not file I/O; see fs/)

Capability bundles:
  core       — agent loop primitives, memory, schedules, subagents
  code-basic — foundational coding/execution tools (fs, search, command, dev)
  extra      — higher-level host/workspace/web integrations
  full       — current default surface, preserving legacy registration order
"""

from __future__ import annotations

import logging

from cortex.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


def _tool_bundles() -> dict[str, tuple]:
    from cortex.tools.agent_tools import TOOLS as AGENT_TOOLS
    from cortex.tools.cmd.executor import TOOLS as COMMAND_TOOLS
    from cortex.tools.cmd.terminal import TOOLS as TERMINAL_TOOLS
    from cortex.tools.dev_tools import TOOLS as DEV_TOOLS
    from cortex.tools.extra import TOOLS as EXTRA_TOOLS
    from cortex.tools.fs import TOOLS as FILE_TOOLS
    from cortex.tools.memory import TOOLS as MEMORY_TOOLS
    from cortex.tools.schedule_tools import TOOLS as SCHEDULE_TOOLS
    from cortex.tools.search_tools import TOOLS as SEARCH_TOOLS
    from cortex.tools.subagent import TOOLS as SUBAGENT_TOOLS
    from cortex.tools.todo_tool import TOOLS as TODO_TOOLS
    from cortex.tools.web_tools import TOOLS as WEB_TOOLS

    core = (
        AGENT_TOOLS,
        TODO_TOOLS,
        MEMORY_TOOLS,
        SUBAGENT_TOOLS,
        SCHEDULE_TOOLS,
    )
    code_basic = (
        FILE_TOOLS,
        SEARCH_TOOLS,
        COMMAND_TOOLS,
        TERMINAL_TOOLS,
        DEV_TOOLS,
    )
    command = (
        COMMAND_TOOLS,
        TERMINAL_TOOLS,
    )
    edits = (
        FILE_TOOLS,
    )
    extra = (
        WEB_TOOLS,
        EXTRA_TOOLS,
    )
    no_search = (
        FILE_TOOLS,
        EXTRA_TOOLS,
        COMMAND_TOOLS,
        TERMINAL_TOOLS,
        AGENT_TOOLS,
        TODO_TOOLS,
        DEV_TOOLS,
        MEMORY_TOOLS,
        SUBAGENT_TOOLS,
        SCHEDULE_TOOLS,
    )

    # Preserve the legacy default order so existing tool-schema ordering stays stable.
    full = (
        FILE_TOOLS,
        SEARCH_TOOLS,
        WEB_TOOLS,
        EXTRA_TOOLS,
        COMMAND_TOOLS,
        TERMINAL_TOOLS,
        AGENT_TOOLS,
        TODO_TOOLS,
        DEV_TOOLS,
        MEMORY_TOOLS,
        SUBAGENT_TOOLS,
        SCHEDULE_TOOLS,
    )

    return {
        "core": core,
        "code-basic": code_basic,
        "command": command,
        "edits": edits,
        "extra": extra,
        "no-search": no_search,
        "full": full,
    }


def _register_bundles(registry: ToolRegistry, bundles: tuple) -> int:
    count = 0
    for tool in (t for bundle in bundles for t in bundle):
        registry.register(tool)
        count += 1
    return count


def register_tool_bundle(registry: ToolRegistry, bundle_name: str) -> None:
    """Register one named capability bundle."""
    bundles = _tool_bundles()
    normalized = bundle_name.strip().lower()
    if normalized not in bundles:
        raise ValueError(f"Unknown tool bundle: {bundle_name}")

    count = _register_bundles(registry, bundles[normalized])
    logger.info("Registered %d tools from bundle %s", count, normalized)


def register_tool_bundles(registry: ToolRegistry, bundle_names: list[str]) -> None:
    """Register several capability bundles in order."""
    for bundle_name in bundle_names:
        register_tool_bundle(registry, bundle_name)


def register_configured_tools(registry: ToolRegistry, config: object) -> None:
    """Register tools according to CascadeConfig.tool_set."""
    from cortex.config.settings import AgentToolSet

    tool_set = getattr(config, "tool_set", AgentToolSet.FULL)
    if isinstance(tool_set, str):
        try:
            tool_set = AgentToolSet(tool_set)
        except ValueError:
            tool_set = AgentToolSet.FULL

    if tool_set in (AgentToolSet.UNSPECIFIED, AgentToolSet.FULL):
        register_tool_bundle(registry, "full")
    elif tool_set == AgentToolSet.ONLY_COMMAND:
        register_tool_bundles(registry, ["core", "command"])
    elif tool_set == AgentToolSet.COMMAND_AND_EDITS:
        register_tool_bundles(registry, ["core", "command", "edits"])
    elif tool_set == AgentToolSet.NO_SEARCH:
        register_tool_bundle(registry, "no-search")
    else:
        register_tool_bundle(registry, "full")


def register_default_tools(registry: ToolRegistry) -> None:
    """Register the default single-agent tool bundle."""
    register_tool_bundle(registry, "full")
