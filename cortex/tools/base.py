"""
Tool base classes — ToolConverter + StepHandler dual abstraction.

This mirrors the core engine's architecture where each tool has:
  1. ToolConverter — generates the OpenAI function schema (name, description, parameters)
  2. StepHandler/StringConverter — executes the tool call and formats the result

Examples from the binary:
  - ViewFileStringConverter / ViewFileTool
  - GrepSearchV2ToolConverter / GrepSearchStringConverter
  - RunCommandStringConverter / RunCommandTool
"""

from __future__ import annotations

import asyncio
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class StepType(str, Enum):
    """
    Cortex step types (from CORTEX_STEP_TYPE_* enums).

    Each step type maps to a tool that the LLM can call.
    """
    # File operations
    VIEW_FILE = "view_file"
    WRITE_TO_FILE = "write_to_file"
    LIST_DIRECTORY = "list_directory"
    FIND = "find"
    CODE_ACTION = "code_action"  # replace_file_content
    VIEW_FILE_OUTLINE = "view_file_outline"
    VIEW_CONTENT_CHUNK = "view_content_chunk"
    RELATED_FILES = "related_files"

    # Search
    GREP_SEARCH = "grep_search"
    FIND_CODE_CONTEXT = "find_code_context"
    FIND_ALL_REFERENCES = "find_all_references"

    # Terminal
    RUN_COMMAND = "run_command"
    COMMAND_STATUS = "command_status"
    READ_TERMINAL = "read_terminal"
    SEND_COMMAND_INPUT = "send_command_input"

    # Agent
    ASK_USER_QUESTION = "ask_user_question"
    FINISH = "finish"
    TODO_LIST = "todo_list"
    TODO_WRITE = "todo_write"
    PLAN_INPUT = "plan_input"
    EXIT_PLAN_MODE = "exit_plan_mode"
    INFORM = "inform"
    SUGGESTED_RESPONSES = "suggested_responses"
    DEEP_THINK = "deep_think"

    # Advanced
    MCP_TOOL = "mcp_tool"
    SEARCH_WEB = "search_web"
    READ_URL_CONTENT = "read_url_content"
    COMPILE = "compile"
    GIT_COMMIT = "git_commit"
    LINT_DIFF = "lint_diff"
    DO_TESTING = "do_testing"
    CLIPBOARD = "clipboard"
    DEPLOY_WEB_APP = "deploy_web_app"
    CHECK_DEPLOY_STATUS = "check_deploy_status"
    CREATE_RECIPE = "create_recipe"
    REPORT_BUGS = "report_bugs"
    EDIT_NOTEBOOK = "edit_notebook"
    READ_NOTEBOOK = "read_notebook"
    PROXY_WEB_SERVER = "proxy_web_server"

    # Internal
    USER_INPUT = "user_input"
    CHECKPOINT = "checkpoint"
    MEMORY = "memory"
    ERROR_MESSAGE = "error_message"
    BLOCKING = "blocking"
    TASK_SUBAGENT = "task_subagent"
    MANAGE_SCHEDULE = "manage_schedule"
    SLEEP_TOOL = "sleep_tool"
    SCHEDULE_CRON = "schedule_cron"
    CREATE_SKILL = "create_skill"
    NOTIFY_USER = "notify_user"
    NOTIFY_WECHAT = "notify_wechat"

    # Swarm / coordinator teams (Phase 5.3)
    TEAM_CREATE = "team_create"
    SEND_MESSAGE = "send_message"
    AWAIT_MESSAGE = "await_message"

    # Browser
    BROWSER_NAVIGATE = "browser_navigate"
    BROWSER_SNAPSHOT = "browser_snapshot"
    BROWSER_SCREENSHOT = "browser_screenshot"
    BROWSER_CLICK = "browser_click"
    BROWSER_FILL = "browser_fill"
    BROWSER_PRESS_KEY = "browser_press_key"
    BROWSER_WAIT_FOR = "browser_wait_for"
    BROWSER_EVALUATE = "browser_evaluate"
    BROWSER_SCROLL = "browser_scroll"
    BROWSER_SELECT = "browser_select"
    BROWSER_ASK_HUMAN = "browser_ask_human"

    # Mac OS Native
    COMPUTER_USE = "computer"


TOOL_STEP_TYPE_ALIASES: dict[str, StepType] = {
    "replace_file_content": StepType.CODE_ACTION,
    "update_plan": StepType.TODO_LIST,
    "view_code_item": StepType.FIND_CODE_CONTEXT,
    "core_memory_append": StepType.MEMORY,
    "core_memory_replace": StepType.MEMORY,
    "memory_save": StepType.MEMORY,
    "memory_search": StepType.MEMORY,
    "memory_get": StepType.MEMORY,
    "memory_list": StepType.MEMORY,
    "memory_delete": StepType.MEMORY,
    "memory_import": StepType.MEMORY,
    "get_subagent_result": StepType.TASK_SUBAGENT,
    "parallel_subagents": StepType.TASK_SUBAGENT,
}


def resolve_step_type(tool_name: str) -> StepType:
    """Map a tool name to its trajectory StepType."""
    alias = TOOL_STEP_TYPE_ALIASES.get(tool_name)
    if alias is not None:
        return alias
    try:
        return StepType(tool_name)
    except ValueError:
        return StepType.MCP_TOOL


class StepStatus(str, Enum):
    """
    Step execution status (from CORTEX_STEP_STATUS_* enums).
    """
    UNSPECIFIED = "unspecified"
    PENDING = "pending"
    RUNNING = "running"
    GENERATING = "generating"
    DONE = "done"
    ERROR = "error"
    CANCELED = "canceled"
    HALTED = "halted"
    SKIPPING = "skipping"
    WAITING = "waiting"
    CLEARED = "cleared"
    INVALID = "invalid"


class StepSource(str, Enum):
    """
    Where a step originated (from CORTEX_STEP_SOURCE_* enums).
    """
    UNSPECIFIED = "unspecified"
    MODEL = "model"          # LLM generated this step
    SYSTEM = "system"        # System generated (checkpoint, memory, etc.)
    MANUAL = "manual"        # Manual invocation
    USER_EXPLICIT = "user_explicit"
    USER_IMPLICIT = "user_implicit"


@dataclass
class ExecutionContext:
    """
    Context passed to StepHandler during execution.

    Provides access to workspace state, tool registry, and configuration.
    """
    workspace_paths: list[str] = field(default_factory=list)
    cwd: str = ""
    allowed_paths: list[str] | None = None  # None = no restriction
    running_commands: dict[str, Any] = field(default_factory=dict)
    background_processes: dict[str, Any] = field(default_factory=dict)
    memory_manager: Any = None  # MemoryManager instance (avoid circular import)

    config: Any = None          # CascadeConfig (avoid circular import)
    tool_registry: Any = None   # ToolRegistry (avoid circular import)
    shared_terminal: Any = None # StatefulTerminal (avoid circular import)
    metadata: dict[str, Any] = field(default_factory=dict)
    file_read_cache: dict[str, tuple[float, str]] = field(default_factory=dict)

    def is_path_allowed(self, path: str) -> bool:
        """Check if a path is within the allowed workspace."""
        import os

        roots: list[str] = []
        if self.allowed_paths is not None:
            roots.extend(self.allowed_paths)
        elif self.workspace_paths:
            roots.extend(self.workspace_paths)
        if not roots:
            return True

        abs_path = os.path.realpath(path)
        for root in roots:
            root_real = os.path.realpath(root)
            if abs_path == root_real or abs_path.startswith(root_real + os.sep):
                return True
        return False

    def get(self, key: str, default: Any = None) -> Any:
        """Dict-like access to context fields."""
        return getattr(self, key, default)


@dataclass
class StepResult:
    """
    Result from a StepHandler execution.

    Contains the output text to return to the LLM, plus metadata.
    """
    output: str
    success: bool = True
    step_type: StepType | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    @classmethod
    def error_result(cls, error_msg: str, step_type: StepType | None = None) -> StepResult:
        return cls(
            output=f"Error: {error_msg}",
            success=False,
            step_type=step_type,
            error=error_msg,
        )


class ToolConverter(ABC):
    """
    Abstract base for converting tool definitions to OpenAI function schema.

    Each concrete converter (e.g., GrepSearchV2ToolConverter) produces:
    {
        "type": "function",
        "function": {
            "name": "grep_search",
            "description": "...",
            "parameters": {...}
        }
    }
    """

    @abstractmethod
    def tool_name(self) -> str:
        """Return the tool name (e.g., 'grep_search')."""
        ...

    @abstractmethod
    def tool_description(self) -> str:
        """Return the tool description for the LLM."""
        ...

    @abstractmethod
    def tool_parameters(self) -> dict:
        """Return JSON Schema for tool parameters."""
        ...

    def step_type(self) -> StepType:
        """Return the corresponding step type."""
        return StepType(self.tool_name())

    def to_openai_tool(self) -> dict:
        """Convert to OpenAI function tool format."""
        return {
            "type": "function",
            "function": {
                "name": self.tool_name(),
                "description": self.tool_description(),
                "parameters": self.tool_parameters(),
            },
        }


class StepHandler(ABC):
    """
    Abstract base for executing a tool call.

    Each concrete handler (e.g., ViewFileStringConverter) takes the parsed
    arguments from the LLM's tool call and produces a StepResult.
    """

    @abstractmethod
    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        """Execute the tool with given arguments and context."""
        ...

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        """
        Execute the tool asynchronously.

        Tools can override this for true async I/O. By default, existing
        synchronous tool implementations run in the event loop's worker pool so
        the async engine can use them without blocking the loop.
        """
        return await asyncio.to_thread(self.execute, arguments, context)

    def validate_arguments(self, arguments: dict[str, Any]) -> str | None:
        """
        Validate arguments before execution.
        Returns error message if invalid, None if valid.
        """
        return None


class Tool(ToolConverter, StepHandler):
    """
    Combined Tool = ToolConverter + StepHandler.

    Most tools in the core engine have a 1:1 relationship between their
    converter and handler, so this combined base class is a convenience.
    """
    pass
