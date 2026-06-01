"""Extra tools package — expanding the toolkit to match Cortex LS (30+ tools total)."""

from cortex.tools.extra.agent_helpers import (
    CreateRecipeTool,
    DeepThinkTool,
    InformTool,
    ReportBugsTool,
    SuggestedResponsesTool,
)
from cortex.tools.extra.deploy import (
    CheckDeployStatusTool,
    DeployWebAppTool,
    ProxyWebServerTool,
)
from cortex.tools.extra.skills_notify import (
    CreateSkillTool,
    NotifyUserTool,
    NotifyWeChatTool,
)
from cortex.tools.extra.workspace import (
    ClipboardTool,
    DoTestingTool,
    EditNotebookTool,
    FindAllReferencesTool,
    ReadNotebookTool,
    RelatedFilesTool,
)
from cortex.tools.file_tools import ViewContentChunkTool, ViewFileOutlineTool

__all__ = [
    "CheckDeployStatusTool",
    "ClipboardTool",
    "CreateRecipeTool",
    "CreateSkillTool",
    "DeepThinkTool",
    "DeployWebAppTool",
    "DoTestingTool",
    "EditNotebookTool",
    "FindAllReferencesTool",
    "InformTool",
    "NotifyUserTool",
    "NotifyWeChatTool",
    "ProxyWebServerTool",
    "ReadNotebookTool",
    "RelatedFilesTool",
    "ReportBugsTool",
    "SuggestedResponsesTool",
    "ViewContentChunkTool",
    "ViewFileOutlineTool",
    "TOOLS",
]

TOOLS = [
    FindAllReferencesTool(),
    RelatedFilesTool(),
    ClipboardTool(),
    DoTestingTool(),
    ReadNotebookTool(),
    EditNotebookTool(),
    DeployWebAppTool(),
    CheckDeployStatusTool(),
    ProxyWebServerTool(),
    DeepThinkTool(),
    InformTool(),
    SuggestedResponsesTool(),
    CreateRecipeTool(),
    ReportBugsTool(),
    CreateSkillTool(),
    NotifyUserTool(),
    NotifyWeChatTool(),
]
