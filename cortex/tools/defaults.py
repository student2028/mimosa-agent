"""Default Cortex tool bundle.

This module owns the built-in tool registry composition. The execution engine
should not need to know every concrete tool class; it only asks this module to
populate a ToolRegistry.

Package layout:
  fs/       — view, write, list, find
  memory/   — core + vector memory tools
  cmd/      — run_command, command_status, terminal
  extra/    — deploy, workspace, skills (not file I/O; see fs/)
"""

from __future__ import annotations

import logging

from cortex.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


def register_default_tools(registry: ToolRegistry) -> None:
    """Register the default single-agent tool bundle."""
    from cortex.tools.agent_tools import TOOLS as AGENT_TOOLS
    from cortex.tools.cmd.executor import TOOLS as COMMAND_TOOLS
    from cortex.tools.dev_tools import TOOLS as DEV_TOOLS
    from cortex.tools.extra import TOOLS as EXTRA_TOOLS
    from cortex.tools.fs import TOOLS as FILE_TOOLS
    from cortex.tools.memory import TOOLS as MEMORY_TOOLS
    from cortex.tools.schedule_tools import TOOLS as SCHEDULE_TOOLS
    from cortex.tools.search_tools import TOOLS as SEARCH_TOOLS
    from cortex.tools.subagent import TOOLS as SUBAGENT_TOOLS
    from cortex.tools.cmd.terminal import TOOLS as TERMINAL_TOOLS
    from cortex.tools.todo_tool import TOOLS as TODO_TOOLS
    from cortex.tools.web_tools import TOOLS as WEB_TOOLS

    bundles = (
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

    count = 0
    for tool in (t for bundle in bundles for t in bundle):
        registry.register(tool)
        count += 1

    logger.info("Registered %d default tools", count)
