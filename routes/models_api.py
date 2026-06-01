"""Model catalogue and tool listing routes."""

from __future__ import annotations

import logging

from dotenv import load_dotenv
from fastapi import APIRouter

from cortex.core.registration import register_default_tools
from cortex.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

router = APIRouter(tags=["models"])


@router.get("/v1/models")
async def list_models():
    from server import MODEL_OPTIONS

    return {"data": MODEL_OPTIONS}


@router.post("/v1/providers/reload")
async def reload_providers():
    """Hot-reload providers from .env without restarting the server."""
    import server
    from server import BASE_DIR
    from cortex.extensions.providers import init_providers

    load_dotenv(BASE_DIR / ".env", override=True)
    (
        server._provider_cfgs,
        server._provider_cfg_map,
        server._active_provider_cfg,
        server.MODEL_OPTIONS,
        server.DEFAULT_API_BASE,
        server.DEFAULT_API_KEY,
    ) = init_providers()

    return {
        "status": "ok",
        "active_provider": server._active_provider_cfg.get("provider", ""),
        "providers": [cfg["provider"] for cfg in server._provider_cfgs],
        "model_count": len(server.MODEL_OPTIONS),
    }


@router.get("/v1/tools")
async def list_available_tools():
    """Return all registered tool names, grouped by category, for frontend UI."""
    reg = ToolRegistry()
    register_default_tools(reg)
    tool_groups = {
        "文件操作": [
            "view_file", "write_to_file", "list_directory", "find",
            "replace_file_content", "view_file_outline", "view_content_chunk", "related_files",
        ],
        "搜索": ["grep_search", "search_web", "find_all_references"],
        "终端": ["run_command", "command_status", "read_terminal"],
        "Agent 核心": [
            "ask_user_question", "finish", "update_plan", "deep_think", "inform", "suggestions",
        ],
        "代码分析": ["view_code_item", "compile", "report_bugs", "git_commit", "lint_diff"],
        "测试部署": ["do_testing", "deploy_web_app", "check_deploy_status"],
        "记忆": [
            "core_memory_append", "core_memory_replace",
            "memory_save", "memory_search", "memory_get", "memory_list", "memory_delete", "memory_import",
        ],
        "工具": [
            "read_url_content", "clipboard", "read_notebook", "edit_notebook",
            "create_recipe", "proxy_web_server",
        ],
        "多 Agent": [
            "task_subagent", "get_subagent_result", "parallel_subagents",
            "team_create", "send_message", "await_message",
        ],
        "日程": ["manage_schedule"],
        "工作项": ["create_work_item", "update_work_item", "list_work_items"],
    }
    all_names = set(reg.list_tool_names())
    return {
        "tools": sorted(all_names),
        "groups": {k: [t for t in v if t in all_names] for k, v in tool_groups.items()},
    }
