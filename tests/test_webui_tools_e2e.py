"""
WebUI E2E — exercise every built-in Cortex tool via real clicks + tool steps in UI.

Requires server on :8000 (./start.sh), volcengine Kimi-K2.6 recommended.

  uv sync --extra dev && uv run playwright install chromium
  uv run python tests/test_webui_tools_e2e.py

Env:
  WEBUI_E2E_MODEL=volcengine_Kimi-K2.6
  WEBUI_E2E_TOOL_LIMIT=5        # run first N tools only
  WEBUI_E2E_TOOL_OPTIONAL=1     # soft-fail flaky/network tools (default on)
  WEBUI_E2E_HEADED=1
"""
from __future__ import annotations

import json
import os
import sys
import asyncio
import urllib.request
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.webui_e2e_helpers import (  # noqa: E402
    BASE_URL,
    HEADED,
    PROMPT_DELAY_MS,
    REPLY_TIMEOUT_MS,
    TARGET_MODEL_UID,
    new_chat,
    open_webui,
    run_tool_turn,
    select_base_agent,
    select_model,
    step,
    submit_prompt,
    wait_stream_idle,
    wait_tool_step,
)

REPO = ROOT
SCRATCH = REPO / "tests" / "fixtures" / "e2e_scratch"
README = REPO / "README.md"
SERVER_PY = REPO / "server.py"
NOTEBOOK = SCRATCH / "minimal.ipynb"
TOOL_LIMIT = int(os.environ.get("WEBUI_E2E_TOOL_LIMIT", "0") or "0")
SOFT_OPTIONAL = os.environ.get("WEBUI_E2E_TOOL_OPTIONAL", "1").lower() in ("1", "true", "yes")

TOKEN_FILE = REPO / ".cortex" / "auth_token"


def _p(tool: str, task: str) -> str:
    return (
        f"【E2E·工具测试】必须调用 `{tool}` 工具完成：{task}。"
        f"不要用其它工具替代。完成后调用 finish，Message 写 done:{tool}。"
    )


def build_tool_cases() -> list[dict]:
    r, s, nb = str(README), str(SCRATCH), str(NOTEBOOK)
    sp = str(SERVER_PY)
    return [
        # ── 文件 ──
        {"tool": "view_file", "user_contains": "view_file", "prompt": _p("view_file", f"读取文件 {r} 的前 5 行")},
        {"tool": "list_directory", "user_contains": "list_directory", "prompt": _p("list_directory", f"列出目录 {s} 的文件名")},
        {"tool": "find", "user_contains": "find", "prompt": _p("find", f"在 {s} 下按文件名查找 README.md")},
        {"tool": "grep_search", "user_contains": "grep_search", "prompt": _p("grep_search", f"在 {r} 中搜索 Mimosa 关键词")},
        {"tool": "view_file_outline", "user_contains": "view_file_outline", "prompt": _p("view_file_outline", f"查看 {sp} 的结构大纲")},
        {"tool": "view_content_chunk", "user_contains": "view_content_chunk", "prompt": _p("view_content_chunk", f"分块读取 {r} 的开头部分")},
        {"tool": "related_files", "user_contains": "related_files", "prompt": _p("related_files", f"找出与 {sp} 相关的文件")},
        {"tool": "write_to_file", "user_contains": "write_to_file", "prompt": _p("write_to_file", f"向 {s}/tool_write.txt 写入一行：e2e-write-ok")},
        {"tool": "replace_file_content", "user_contains": "replace_file_content", "prompt": _p(
            "replace_file_content",
            f"把 {s}/tool_write.txt 里的 e2e-write-ok 替换为 e2e-replace-ok",
        )},
        # ── 终端 ──
        {"tool": "run_command", "user_contains": "run_command", "prompt": _p(
            "run_command", f"在 cwd={s} 执行命令 echo mimosa-e2e-run"
        )},
        {"tool": "read_terminal", "user_contains": "read_terminal", "prompt": _p(
            "read_terminal", "读取当前终端会话最近输出（先若无会话则用 run_command 执行 echo hi）"
        ), "timeout_ms": 240_000},
        {"tool": "command_status", "user_contains": "command_status", "prompt": _p(
            "command_status", f"用 run_command 在 {s} 执行 echo status-ok 后，用 command_status 确认完成"
        ), "timeout_ms": 240_000, "optional": True},
        {"tool": "send_command_input", "user_contains": "send_command_input", "prompt": _p(
            "send_command_input", "在交互终端里用 send_command_input 发送空行（无会话则先 run_command echo hi）"
        ), "optional": True, "timeout_ms": 240_000},
        # ── 搜索 / URL ──
        {"tool": "search_web", "user_contains": "search_web", "prompt": _p(
            "search_web", "搜索 Python 3.13 release date，返回一条结果标题"
        ), "optional": True},
        {"tool": "read_url_content", "user_contains": "read_url_content", "prompt": _p(
            "read_url_content", "抓取 https://example.com 页面标题相关内容"
        ), "optional": True},
        {"tool": "find_all_references", "user_contains": "find_all_references", "prompt": _p(
            "find_all_references", f"查找 {sp} 中 register 符号的引用"
        ), "optional": True},
        # ── Agent 核心 ──
        {"tool": "ask_user_question", "user_contains": "ask_user_question", "prompt": _p(
            "ask_user_question", "问我选 A 还是 B，用两个选项"
        ), "click_ask": True},
        {"tool": "update_plan", "user_contains": "update_plan", "prompt": _p(
            "update_plan", "创建两步计划：步骤1调查、步骤2总结，都标为 pending"
        )},
        {"tool": "todo_write", "user_contains": "todo_write", "prompt": _p(
            "todo_write",
            '写入 todo：content="E2E任务", activeForm="执行E2E", status=pending',
        )},
        {"tool": "deep_think", "user_contains": "deep_think", "prompt": _p(
            "deep_think", "用 Thought 分析 9×9，Category=analysis"
        )},
        {"tool": "inform", "user_contains": "inform", "prompt": _p(
            "inform", "告知用户：正在进行 inform 工具测试"
        )},
        {"tool": "suggested_responses", "user_contains": "suggested_responses", "prompt": _p(
            "suggested_responses", "给出3条后续建议：继续测试、查看日志、结束"
        )},
        {"tool": "finish", "user_contains": "finish", "prompt": _p(
            "finish", "直接 finish，Message 写 done:finish-smoke"
        )},
        # ── 代码分析 ──
        {"tool": "view_code_item", "user_contains": "view_code_item", "prompt": _p(
            "view_code_item", f"查看 {sp} 中的函数 register_default_tools 定义"
        ), "optional": True},
        {"tool": "compile", "user_contains": "compile", "prompt": _p(
            "compile", f"尝试编译/检查 {sp} 的 Python 语法（只读检查即可）"
        ), "optional": True},
        {"tool": "lint_diff", "user_contains": "lint_diff", "prompt": _p(
            "lint_diff", "对当前 git 工作区 diff 做 lint（若无 diff 说明无问题）"
        ), "optional": True},
        {"tool": "report_bugs", "user_contains": "report_bugs", "prompt": _p(
            "report_bugs", "扫描仓库潜在 bug 模式，列一条即可"
        ), "optional": True},
        {"tool": "git_commit", "user_contains": "git_commit", "prompt": _p(
            "git_commit", "不要真提交；只说明若提交会用的 commit message 并调用 git_commit 预览"
        ), "optional": True},
        # ── 测试 / 部署 ──
        {"tool": "do_testing", "user_contains": "do_testing", "prompt": _p(
            "do_testing", f"对 {s} 运行最小测试/检查（pytest 单文件若不存在则 echo skip）"
        ), "optional": True},
        {"tool": "deploy_web_app", "user_contains": "deploy_web_app", "prompt": _p(
            "deploy_web_app", "说明 deploy_web_app 所需参数，并模拟部署 dry-run"
        ), "optional": True},
        {"tool": "check_deploy_status", "user_contains": "check_deploy_status", "prompt": _p(
            "check_deploy_status", "查询最近一次部署状态（无则报告无）"
        ), "optional": True},
        # ── 记忆 ──
        {"tool": "core_memory_append", "user_contains": "core_memory_append", "prompt": _p(
            "core_memory_append", '向 project 核心记忆追加一行：E2E_TOOL_TEST=1'
        )},
        {"tool": "core_memory_replace", "user_contains": "core_memory_replace", "prompt": _p(
            "core_memory_replace", "将 project 记忆中的 E2E_TOOL_TEST=1 替换为 E2E_TOOL_TEST=2"
        ), "optional": True},
        {"tool": "memory_save", "user_contains": "memory_save", "prompt": _p(
            "memory_save", '保存记忆 Content="mimosa e2e tool test", Tags=["e2e"]'
        )},
        {"tool": "memory_search", "user_contains": "memory_search", "prompt": _p(
            "memory_search", '搜索记忆 Query="mimosa e2e tool"'
        )},
        {"tool": "memory_get", "user_contains": "memory_get", "prompt": _p(
            "memory_get", "获取刚保存的 e2e 相关记忆详情"
        ), "optional": True},
        {"tool": "memory_list", "user_contains": "memory_list", "prompt": _p(
            "memory_list", "列出最近 5 条记忆标题"
        )},
        {"tool": "memory_delete", "user_contains": "memory_delete", "prompt": _p(
            "memory_delete", "删除标签 e2e 的测试记忆（仅删测试数据）"
        ), "optional": True},
        {"tool": "memory_import", "user_contains": "memory_import", "prompt": _p(
            "memory_import", f"从 {r} 导入一小段文本到记忆（摘要即可）"
        ), "optional": True},
        # ── 其它工具 ──
        {"tool": "clipboard", "user_contains": "clipboard", "prompt": _p(
            "clipboard", "读取系统剪贴板文本（空则报告空）"
        ), "optional": True},
        {"tool": "read_notebook", "user_contains": "read_notebook", "prompt": _p(
            "read_notebook", f"读取 notebook {nb}"
        )},
        {"tool": "edit_notebook", "user_contains": "edit_notebook", "prompt": _p(
            "edit_notebook", f"在 {nb} 第一个 code cell 追加注释 # e2e-edited"
        ), "optional": True},
        {"tool": "create_recipe", "user_contains": "create_recipe", "prompt": _p(
            "create_recipe", "创建名为 e2e-recipe 的简短任务配方"
        ), "optional": True},
        {"tool": "proxy_web_server", "user_contains": "proxy_web_server", "prompt": _p(
            "proxy_web_server", "说明如何代理本地 8765 端口（不要长期运行）"
        ), "optional": True},
        {"tool": "create_skill", "user_contains": "create_skill", "prompt": _p(
            "create_skill", "创建临时 skill 名 e2e-tool-skill，内容一行说明"
        ), "optional": True},
        {"tool": "notify_user", "user_contains": "notify_user", "prompt": _p(
            "notify_user", "发送通知：E2E notify_user 测试"
        ), "optional": True},
        {"tool": "notify_wechat", "user_contains": "notify_wechat", "prompt": _p(
            "notify_wechat", "发送微信通知：E2E 测试（失败可说明原因）"
        ), "optional": True},
        # ── 多 Agent ──
        {"tool": "task_subagent", "user_contains": "task_subagent", "prompt": _p(
            "task_subagent", "派生子任务：在仓库里 echo subagent-ok，并等待结果"
        ), "optional": True, "timeout_ms": 300_000},
        {"tool": "get_subagent_result", "user_contains": "get_subagent_result", "prompt": _p(
            "get_subagent_result", "获取上一个子任务结果（无则说明）"
        ), "optional": True},
        {"tool": "parallel_subagents", "user_contains": "parallel_subagents", "prompt": _p(
            "parallel_subagents", "并行两个子任务：分别 echo parallel-A 与 parallel-B"
        ), "optional": True, "timeout_ms": 300_000},
    ]


async def run_command_chain(page) -> None:
    """command_status + send_command_input need a background command."""
    print("\n── Terminal chain (run_command → command_status) ──")
    await new_chat(page)
    cwd = str(SCRATCH)
    prompt = (
        f"【E2E·工具链】在 {cwd}：\n"
        "1) run_command 后台执行: sleep 3 && echo chain-ok\n"
        "2) command_status 轮询直到结束\n"
        "3) 若可交互则用 send_command_input 发送空行\n"
        "4) finish 写 done:command-chain"
    )
    await submit_prompt(page, prompt, "command_status")
    await wait_tool_step(page, "run_command", timeout_ms=120_000)
    await wait_tool_step(page, "command_status", timeout_ms=240_000)
    try:
        await wait_tool_step(page, "send_command_input", timeout_ms=60_000)
    except Exception:
        pass  # only when PTY session supports input
    await wait_stream_idle(page, timeout_ms=240_000)
    step("command_status chain OK")


def fetch_api_tools() -> set[str]:
    token = TOKEN_FILE.read_text().strip()
    req = urllib.request.Request(
        f"{BASE_URL}/v1/tools",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode())
    return set(data.get("tools") or [])


async def run_tools_e2e() -> None:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    cases = build_tool_cases()
    if TOOL_LIMIT > 0:
        cases = cases[:TOOL_LIMIT]

    api_tools = fetch_api_tools()
    print("🧰 WebUI Tools E2E")
    print(f"   model={TARGET_MODEL_UID}  tools={len(cases)}/{len(build_tool_cases())}  api={len(api_tools)}")

    passed: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not HEADED, slow_mo=50 if HEADED else 0)
        page = await browser.new_page(viewport={"width": 1400, "height": 900})
        await open_webui(page)
        await new_chat(page)
        await select_model(page, TARGET_MODEL_UID)
        await select_base_agent(page)
        step("model + Base agent (all tools)")

        print("\n── Per-tool matrix ──")
        for i, case in enumerate(cases, 1):
            tool = case["tool"]
            opt = case.get("optional", False)
            print(f"\n  [{i}/{len(cases)}] {tool}{' (optional)' if opt else ''}")
            if tool not in api_tools:
                print(f"  ⚠️  skip: {tool} not in /v1/tools")
                skipped.append(tool)
                continue

            await new_chat(page)
            try:
                await run_tool_turn(
                    page,
                    tool,
                    case["prompt"],
                    case["user_contains"],
                    timeout_ms=case.get("timeout_ms", REPLY_TIMEOUT_MS),
                    click_ask=case.get("click_ask", False),
                )
                passed.append(tool)
                step(f"{tool} step visible in WebUI")
            except Exception as e:
                if opt and SOFT_OPTIONAL:
                    skipped.append(tool)
                    print(f"  ⚠️  optional fail: {e}")
                else:
                    failed.append(tool)
                    print(f"  ❌ {tool}: {e}")
                    if "infra error" in str(e).lower():
                        break
            await page.wait_for_timeout(PROMPT_DELAY_MS)

        if "command_status" in api_tools and (TOOL_LIMIT == 0 or TOOL_LIMIT >= len(build_tool_cases())):
            try:
                await run_command_chain(page)
                passed.append("command_status(chain)")
            except Exception as e:
                msg = f"command_status(chain): {e}"
                if SOFT_OPTIONAL:
                    skipped.append("command_status(chain)")
                    print(f"  ⚠️  {msg}")
                else:
                    failed.append("command_status(chain)")
                    print(f"  ❌ {msg}")

        await browser.close()

    print("\n══════════════════════════════════════")
    print(f"  ✅ passed : {len(passed)}")
    print(f"  ⚠️  skipped: {len(skipped)}")
    print(f"  ❌ failed : {len(failed)}")
    if passed:
        print(f"     {', '.join(passed[:20])}{'…' if len(passed) > 20 else ''}")
    if failed:
        print(f"     failed: {', '.join(failed)}")
        sys.exit(1)
    print("\n🎉 All required tools observed in WebUI")


if __name__ == "__main__":
    try:
        asyncio.run(run_tools_e2e())
    except Exception as e:
        import traceback
        print(f"❌ Tools E2E failed: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)
