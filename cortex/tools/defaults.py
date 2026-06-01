"""Default Cortex tool bundle.

This module owns the built-in tool registry composition. The execution engine
should not need to know every concrete tool class; it only asks this module to
populate a ToolRegistry.
"""

from __future__ import annotations

import logging

from cortex.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


def register_default_tools(registry: ToolRegistry) -> None:
    """Register the default single-agent tool bundle."""
    from cortex.tools.agent_tools import (
        AskUserQuestionTool,
        CoreMemoryAppendTool,
        CoreMemoryReplaceTool,
        FinishTool,
        UpdatePlanTool,
    )
    from cortex.tools.advanced_tools import (
        CompileTool,
        GitCommitTool,
        LintDiffTool,
        ReadTerminalTool,
        ReadUrlContentTool,
        SearchWebTool,
        ViewCodeItemTool,
    )
    from cortex.tools.extra_tools import (
        CheckDeployStatusTool,
        ClipboardTool,
        CreateRecipeTool,
        CreateSkillTool,
        DeepThinkTool,
        DeployWebAppTool,
        DoTestingTool,
        EditNotebookTool,
        FindAllReferencesTool,
        InformTool,
        NotifyUserTool,
        NotifyWeChatTool,
        ProxyWebServerTool,
        ReadNotebookTool,
        RelatedFilesTool,
        ReportBugsTool,
        SuggestedResponsesTool,
        ViewContentChunkTool,
        ViewFileOutlineTool,
    )
    from cortex.tools.command_tools import (
        CommandStatusTool,
        RunCommandTool,
        SendCommandInputTool,
    )
    from cortex.tools.file_tools import (
        FindTool,
        ListDirectoryTool,
        ReplaceFileContentTool,
        ViewFileTool,
        WriteToFileTool,
    )
    from cortex.tools.memory_tools import (
        MemoryDeleteTool,
        MemoryGetTool,
        MemoryImportTool,
        MemoryListTool,
        MemorySaveTool,
        MemorySearchTool,
    )
    from cortex.tools.search_tools import GrepSearchTool
    from cortex.tools.subagent import (
        GetSubagentResultTool,
        ParallelSubagentTool,
        TaskSubagentTool,
    )
    from cortex.tools.todo_tool import TodoWriteTool

    tools = [
        ViewFileTool(),
        WriteToFileTool(),
        ListDirectoryTool(),
        FindTool(),
        ReplaceFileContentTool(),
        ViewFileOutlineTool(),
        ViewContentChunkTool(),
        RelatedFilesTool(),
        GrepSearchTool(),
        SearchWebTool(),
        ReadUrlContentTool(),
        FindAllReferencesTool(),
        RunCommandTool(),
        CommandStatusTool(),
        SendCommandInputTool(),
        ReadTerminalTool(),
        AskUserQuestionTool(),
        FinishTool(),
        UpdatePlanTool(),
        TodoWriteTool(),
        DeepThinkTool(),
        InformTool(),
        SuggestedResponsesTool(),
        ViewCodeItemTool(),
        CompileTool(),
        ReportBugsTool(),
        GitCommitTool(),
        LintDiffTool(),
        DoTestingTool(),
        DeployWebAppTool(),
        CheckDeployStatusTool(),
        CoreMemoryAppendTool(),
        CoreMemoryReplaceTool(),
        MemorySaveTool(),
        MemorySearchTool(),
        MemoryGetTool(),
        MemoryListTool(),
        MemoryDeleteTool(),
        MemoryImportTool(),
        ClipboardTool(),
        ReadNotebookTool(),
        EditNotebookTool(),
        CreateRecipeTool(),
        ProxyWebServerTool(),
        TaskSubagentTool(),
        GetSubagentResultTool(),
        ParallelSubagentTool(),
        CreateSkillTool(),
        NotifyUserTool(),
        NotifyWeChatTool(),
    ]

    for tool in tools:
        registry.register(tool)

    logger.info("Registered %d default tools", len(tools))
