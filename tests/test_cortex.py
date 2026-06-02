"""
Comprehensive tests for the Cortex Agent Framework.

Tests cover all 4 core features:
1. Agent Loop (engine, trajectory, config)
2. Tool System (base, registry, file/search/command/agent tools)
3. LLM Interface (message, models, client parsers)
4. Memory System (types, store, manager)
"""
import asyncio
import builtins
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace

import pytest

# ── Feature 3: LLM Message Types ──

from cortex.llm.context_window import truncate_messages, truncate_messages_async
from cortex.llm.message import ChatMessage, FunctionCall, Role, ToolCall


class TestChatMessage:
    def test_system_message(self):
        msg = ChatMessage.system("You are helpful.")
        assert msg.role == Role.SYSTEM
        assert msg.content == "You are helpful."
        d = msg.to_dict()
        assert d == {"role": "system", "content": "You are helpful."}

    def test_user_message(self):
        msg = ChatMessage.user("Hello")
        assert msg.role == Role.USER
        assert msg.content == "Hello"

    def test_assistant_with_tool_calls(self):
        tc = ToolCall.create("view_file", {"AbsolutePath": "/tmp/test.py"})
        msg = ChatMessage.assistant(tool_calls=[tc])
        assert msg.has_tool_calls()
        assert len(msg.tool_calls) == 1
        assert msg.tool_calls[0].function.name == "view_file"

    def test_tool_result(self):
        msg = ChatMessage.tool_result("call_123", "file content here", name="view_file")
        assert msg.role == Role.TOOL
        assert msg.tool_call_id == "call_123"
        assert msg.content == "file content here"

    def test_roundtrip_serialization(self):
        tc = ToolCall.create("grep_search", {"Query": "hello", "SearchPath": "/tmp"})
        msg = ChatMessage.assistant(content=None, tool_calls=[tc])
        d = msg.to_dict()
        restored = ChatMessage.from_dict(d)
        assert restored.role == Role.ASSISTANT
        assert restored.has_tool_calls()
        assert restored.tool_calls[0].function.name == "grep_search"
        assert json.loads(restored.tool_calls[0].function.arguments)["Query"] == "hello"


class TestToolCall:
    def test_create(self):
        tc = ToolCall.create("run_command", {"CommandLine": "ls", "Cwd": "/tmp"})
        assert tc.function.name == "run_command"
        assert tc.type == "function"
        assert tc.id.startswith("call_")
        args = tc.function.parsed_arguments()
        assert args["CommandLine"] == "ls"

    def test_from_dict(self):
        data = {
            "id": "call_abc123",
            "type": "function",
            "function": {"name": "view_file", "arguments": '{"AbsolutePath": "/f"}'},
        }
        tc = ToolCall.from_dict(data)
        assert tc.id == "call_abc123"
        assert tc.function.name == "view_file"
        assert tc.function.parsed_arguments()["AbsolutePath"] == "/f"


# ── Feature 3: Model Registry ──

from cortex.llm.models import ModelInfo, ModelProvider, ModelRegistry, get_model_registry


class TestModelRegistry:
    def test_builtin_models(self):
        reg = ModelRegistry()
        assert reg.get("gpt-4o") is not None
        assert reg.get("claude-4-sonnet") is not None
        assert reg.get("deepseek-r1") is not None

    def test_default_model(self):
        reg = ModelRegistry()
        default = reg.get_default()
        assert default.name == "gpt-4o"

    def test_register_custom(self):
        reg = ModelRegistry()
        custom = ModelInfo("my-model", "my-model-v1", ModelProvider.CUSTOM, max_context_tokens=8000)
        reg.register(custom)
        assert reg.get("my-model") is not None
        assert reg.get("my-model").max_context_tokens == 8000

    def test_list_models(self):
        reg = ModelRegistry()
        names = reg.list_names()
        assert len(names) >= 10  # We registered 11 builtins


# ── Feature 3: LLM Tool Call Parsers ──

from cortex.llm.client import HermesToolCallParser, XMLToolCallParser


class TestToolCallParsers:
    def test_hermes_parse(self):
        text = '[TOOL_CALLS][{"name": "view_file", "arguments": {"AbsolutePath": "/tmp/x"}}]'
        calls = HermesToolCallParser.parse(text)
        assert calls is not None
        assert len(calls) == 1
        assert calls[0].function.name == "view_file"

    def test_hermes_no_match(self):
        assert HermesToolCallParser.parse("just normal text") is None

    def test_xml_parse(self):
        text = '<function=run_command>{"CommandLine": "ls", "Cwd": "/tmp"}</function>'
        calls = XMLToolCallParser.parse(text)
        assert calls is not None
        assert len(calls) == 1
        assert calls[0].function.name == "run_command"

    def test_xml_no_match(self):
        assert XMLToolCallParser.parse("no xml here") is None

    def test_xml_multiple(self):
        text = (
            '<function=view_file>{"AbsolutePath": "/a"}</function>'
            '<function=list_directory>{"DirectoryPath": "/b"}</function>'
        )
        calls = XMLToolCallParser.parse(text)
        assert calls is not None
        assert len(calls) == 2


# ── Feature 2: Tool Base Classes ──

from cortex.tools.base import ExecutionContext, StepResult, StepStatus, StepType, Tool


class TestToolBase:
    def test_step_types_exist(self):
        assert StepType.VIEW_FILE.value == "view_file"
        assert StepType.RUN_COMMAND.value == "run_command"
        assert StepType.FINISH.value == "finish"
        assert StepType.MCP_TOOL.value == "mcp_tool"

    def test_step_status(self):
        assert StepStatus.PENDING.value == "pending"
        assert StepStatus.DONE.value == "done"
        assert StepStatus.ERROR.value == "error"

    def test_execution_context_path_check(self):
        ctx = ExecutionContext(allowed_paths=["/Users/test/project"])
        assert ctx.is_path_allowed("/Users/test/project/src/main.py")
        assert not ctx.is_path_allowed("/etc/passwd")

    def test_execution_context_unrestricted(self):
        ctx = ExecutionContext(allowed_paths=None)
        assert ctx.is_path_allowed("/any/path")

    def test_step_result_error(self):
        r = StepResult.error_result("file not found", StepType.VIEW_FILE)
        assert not r.success
        assert r.error == "file not found"
        assert "Error:" in r.output


# ── Feature 2: Tool Registry ──

from cortex.tools.registry import ToolRegistry


class DummyTool(Tool):
    def tool_name(self): return "dummy"
    def tool_description(self): return "A dummy tool"
    def tool_parameters(self): return {"type": "object", "properties": {}}
    def execute(self, arguments, context): return StepResult(output="ok")


class SubmitAlphaTool(Tool):
    def tool_name(self):
        return "submit_alpha"

    def tool_description(self):
        return "Submit an alpha candidate."

    def tool_parameters(self):
        return {"type": "object", "properties": {}}

    def execute(self, arguments, context):
        return StepResult(output="Submission accepted", step_type=StepType.MCP_TOOL)


class TestToolRegistry:
    def test_register_and_get(self):
        reg = ToolRegistry()
        reg.register(DummyTool())
        assert reg.has_tool("dummy")
        assert reg.get_handler("dummy") is not None
        assert reg.get_converter("dummy") is not None

    def test_openai_tools_format(self):
        reg = ToolRegistry()
        reg.register(DummyTool())
        tools = reg.get_openai_tools()
        assert len(tools) == 1
        t = tools[0]
        assert t["type"] == "function"
        assert t["function"]["name"] == "dummy"
        assert "description" in t["function"]
        assert "parameters" in t["function"]

    def test_exclude(self):
        reg = ToolRegistry()
        reg.register(DummyTool())
        tools = reg.get_openai_tools(exclude={"dummy"})
        assert len(tools) == 0

    def test_contains(self):
        reg = ToolRegistry()
        reg.register(DummyTool())
        assert "dummy" in reg
        assert "nonexistent" not in reg


class TestToolBundles:
    def test_core_bundle_excludes_code_execution_tools(self):
        from cortex.tools.defaults import register_tool_bundle

        reg = ToolRegistry()
        register_tool_bundle(reg, "core")

        assert reg.has_tool("finish")
        assert reg.has_tool("ask_user_question")
        assert reg.has_tool("memory_search")
        assert reg.has_tool("schedule_cron")
        assert not reg.has_tool("run_command")
        assert not reg.has_tool("write_to_file")
        assert not reg.has_tool("grep_search")

    def test_code_basic_bundle_registers_foundational_coding_tools(self):
        from cortex.tools.defaults import register_tool_bundle

        reg = ToolRegistry()
        register_tool_bundle(reg, "code-basic")

        assert reg.has_tool("run_command")
        assert reg.has_tool("command_status")
        assert reg.has_tool("read_terminal")
        assert reg.has_tool("view_file")
        assert reg.has_tool("write_to_file")
        assert reg.has_tool("grep_search")
        assert reg.has_tool("compile")
        assert not reg.has_tool("notify_user")

    def test_full_bundle_matches_default_tools(self):
        from cortex.tools.defaults import register_default_tools, register_tool_bundle

        default_reg = ToolRegistry()
        register_default_tools(default_reg)
        full_reg = ToolRegistry()
        register_tool_bundle(full_reg, "full")

        assert set(default_reg._converters) == set(full_reg._converters)

    def test_register_configured_tools_respects_only_command_tool_set(self):
        from cortex.config.settings import AgentToolSet, CascadeConfig
        from cortex.tools.defaults import register_configured_tools

        cfg = CascadeConfig(tool_set=AgentToolSet.ONLY_COMMAND)
        reg = ToolRegistry()
        register_configured_tools(reg, cfg)

        assert reg.has_tool("finish")
        assert reg.has_tool("run_command")
        assert reg.has_tool("command_status")
        assert reg.has_tool("read_terminal")
        assert not reg.has_tool("write_to_file")
        assert not reg.has_tool("grep_search")
        assert not reg.has_tool("notify_user")

    def test_register_configured_tools_full_matches_default(self):
        from cortex.config.settings import CascadeConfig
        from cortex.tools.defaults import register_configured_tools, register_default_tools

        default_reg = ToolRegistry()
        register_default_tools(default_reg)
        configured_reg = ToolRegistry()
        register_configured_tools(configured_reg, CascadeConfig())

        assert set(default_reg._converters) == set(configured_reg._converters)


# ── Feature 2: File Tools ──

from cortex.tools.fs import (
    FindTool, ListDirectoryTool, ReplaceFileContentTool, ViewFileTool, WriteToFileTool,
)


class TestFileTools:
    def test_view_file(self, tmp_path):
        f = tmp_path / "test.py"
        f.write_text("line1\nline2\nline3\n")
        tool = ViewFileTool()
        ctx = ExecutionContext()
        result = tool.execute({"AbsolutePath": str(f)}, ctx)
        assert result.success
        assert "line1" in result.output
        assert "line2" in result.output

    def test_view_file_with_range(self, tmp_path):
        f = tmp_path / "test.py"
        f.write_text("\n".join(f"line{i}" for i in range(1, 20)))
        tool = ViewFileTool()
        result = tool.execute({"AbsolutePath": str(f), "StartLine": 5, "EndLine": 8}, ExecutionContext())
        assert result.success
        assert "line5" in result.output
        assert "line8" in result.output

    def test_view_file_output_uses_real_newlines(self, tmp_path):
        f = tmp_path / "test.py"
        f.write_text("alpha\nbeta\n")
        result = ViewFileTool().execute({"AbsolutePath": str(f)}, ExecutionContext())
        assert result.success
        assert "\n" in result.output
        assert "\\n" not in result.output
        assert result.output.index("alpha") < result.output.index("beta")

    def test_view_nonexistent(self):
        tool = ViewFileTool()
        result = tool.execute({"AbsolutePath": "/nonexistent/file.py"}, ExecutionContext())
        assert not result.success

    def test_write_file(self, tmp_path):
        target = str(tmp_path / "new_file.py")
        tool = WriteToFileTool()
        result = tool.execute({"TargetFile": target, "CodeContent": "print('hello')\n"}, ExecutionContext())
        assert result.success
        assert os.path.exists(target)
        assert open(target).read() == "print('hello')\n"

    def test_write_file_line_count_metadata(self, tmp_path):
        target = str(tmp_path / "lines.txt")
        content = "a\nb\nc\n"
        result = WriteToFileTool().execute(
            {"TargetFile": target, "CodeContent": content, "Overwrite": True},
            ExecutionContext(),
        )
        assert result.success
        assert result.metadata["lines"] == 3

    def test_write_no_overwrite(self, tmp_path):
        f = tmp_path / "existing.py"
        f.write_text("old")
        tool = WriteToFileTool()
        result = tool.execute({"TargetFile": str(f), "CodeContent": "new"}, ExecutionContext())
        assert not result.success
        assert "already exists" in result.output

    def test_write_with_overwrite(self, tmp_path):
        f = tmp_path / "existing.py"
        f.write_text("old")
        tool = WriteToFileTool()
        result = tool.execute({"TargetFile": str(f), "CodeContent": "new", "Overwrite": True}, ExecutionContext())
        assert result.success
        assert f.read_text() == "new"

    def test_list_directory(self, tmp_path):
        (tmp_path / "a.py").write_text("a")
        (tmp_path / "b.txt").write_text("b")
        (tmp_path / "subdir").mkdir()
        tool = ListDirectoryTool()
        result = tool.execute({"DirectoryPath": str(tmp_path)}, ExecutionContext())
        assert result.success
        assert "a.py" in result.output
        assert "subdir" in result.output

    def test_list_directory_output_uses_real_newlines(self, tmp_path):
        (tmp_path / "a.py").write_text("a")
        (tmp_path / "b.txt").write_text("b")
        result = ListDirectoryTool().execute({"DirectoryPath": str(tmp_path)}, ExecutionContext())
        assert result.success
        assert "\n" in result.output
        assert "\\n" not in result.output

    def test_find_tool(self, tmp_path):
        (tmp_path / "hello.py").write_text("x")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "world.py").write_text("y")
        tool = FindTool()
        result = tool.execute({"SearchDirectory": str(tmp_path), "Pattern": "*.py"}, ExecutionContext())
        assert result.success
        assert "hello.py" in result.output
        assert "world.py" in result.output

    def test_replace_content(self, tmp_path):
        f = tmp_path / "code.py"
        f.write_text("def hello():\n    return 'old'\n")
        tool = ReplaceFileContentTool()
        result = tool.execute({
            "TargetFile": str(f),
            "TargetContent": "return 'old'",
            "ReplacementContent": "return 'new'",
        }, ExecutionContext())
        assert result.success
        assert "return 'new'" in f.read_text()

    def test_replace_not_found(self, tmp_path):
        f = tmp_path / "code.py"
        f.write_text("hello world")
        tool = ReplaceFileContentTool()
        result = tool.execute({
            "TargetFile": str(f),
            "TargetContent": "nonexistent text",
            "ReplacementContent": "new",
        }, ExecutionContext())
        assert not result.success

    def test_openai_schema(self):
        tool = ViewFileTool()
        schema = tool.to_openai_tool()
        assert schema["type"] == "function"
        assert schema["function"]["name"] == "view_file"
        params = schema["function"]["parameters"]
        assert "AbsolutePath" in params["properties"]
        assert "AbsolutePath" in params["required"]


# ── Feature 2: Search Tools ──

from cortex.tools.search_tools import GrepSearchTool


class TestSearchTools:
    def test_grep_python_fallback(self, tmp_path):
        f = tmp_path / "test.py"
        f.write_text("alpha\nbeta\ngamma\nalpha again\n")
        tool = GrepSearchTool()
        result = tool.execute({
            "Query": "alpha",
            "SearchPath": str(tmp_path),
            "MatchPerLine": True,
        }, ExecutionContext())
        assert result.success
        assert "alpha" in result.output
        assert "2 matches" in result.output or "Found" in result.output

    def test_grep_no_matches(self, tmp_path):
        f = tmp_path / "test.py"
        f.write_text("hello world\n")
        tool = GrepSearchTool()
        result = tool.execute({"Query": "zzzzz", "SearchPath": str(tmp_path)}, ExecutionContext())
        assert "No matches" in result.output

    def test_grep_case_insensitive(self, tmp_path):
        f = tmp_path / "test.py"
        f.write_text("Hello World\n")
        tool = GrepSearchTool()
        result = tool.execute({
            "Query": "hello",
            "SearchPath": str(tmp_path),
            "CaseInsensitive": True,
        }, ExecutionContext())
        assert "Hello World" in result.output


# ── Feature 2: Command Tools ──

import asyncio

from cortex.tools.cmd.executor import (
    CommandStatusTool,
    RunCommandTool,
    SendCommandInputTool,
)


class TestCommandTools:
    def test_run_command(self):
        tool = RunCommandTool()
        result = tool.execute({"CommandLine": "echo hello_test", "Cwd": "/tmp"}, ExecutionContext())
        assert result.success
        assert "hello_test" in result.output
        assert "exit code 0" in result.output

    def test_run_command_failure(self):
        tool = RunCommandTool()
        result = tool.execute({"CommandLine": "false", "Cwd": "/tmp"}, ExecutionContext())
        assert not result.success

    def test_run_missing_cwd(self):
        tool = RunCommandTool()
        result = tool.execute({"CommandLine": "ls"}, ExecutionContext())
        assert not result.success
        assert "Cwd is required" in result.output

    def test_command_status_not_found(self):
        tool = CommandStatusTool()
        result = tool.execute({"CommandId": "nonexistent"}, ExecutionContext())
        assert not result.success

    def test_send_command_input_requires_pty(self):
        tool = SendCommandInputTool()
        result = tool.execute(
            {"TerminalId": "abc123", "Terminate": True},
            ExecutionContext(),
        )
        assert not result.success
        assert "No shared terminal" in result.output

    def test_send_command_input_wrong_terminal_id(self):
        from cortex.utils.terminal import StatefulTerminal

        term = StatefulTerminal(cwd="/tmp")
        try:
            ctx = ExecutionContext(shared_terminal=term)
            tool = SendCommandInputTool()
            result = tool.execute(
                {"TerminalId": "wrong_id_not_matching", "Terminate": True},
                ctx,
            )
            assert not result.success
            assert "mismatch" in result.output.lower()
        finally:
            term.terminate()

    def test_send_command_input_requires_input_when_not_terminating(self):
        from cortex.utils.terminal import StatefulTerminal

        term = StatefulTerminal(cwd="/tmp")
        try:
            ctx = ExecutionContext(shared_terminal=term)
            tool = SendCommandInputTool()
            result = tool.execute(
                {"TerminalId": term.id, "Terminate": False, "Input": ""},
                ctx,
            )
            assert not result.success
            assert "Input is required" in result.output
        finally:
            term.terminate()

    def test_send_command_input_interrupt_unlocks_run_command(self):
        """After timeout background, Terminate frees the PTY for new commands."""
        from cortex.utils.terminal import StatefulTerminal

        term = StatefulTerminal(cwd="/tmp")
        try:
            ctx = ExecutionContext(shared_terminal=term)
            run_tool = RunCommandTool()
            # Single long sleep only — avoid `sleep; echo x` where Ctrl-C skips to `echo x`
            # and pollutes the next run_command capture.
            bg = run_tool.execute(
                {
                    "CommandLine": "sleep 120",
                    "Cwd": "/tmp",
                    "TimeoutSeconds": 1,
                },
                ctx,
            )
            assert "timed out" in bg.output.lower() or "background" in bg.output.lower()
            assert term.bg_running is True

            send_tool = SendCommandInputTool()
            stop = send_tool.execute(
                {"TerminalId": term.id, "Terminate": True},
                ctx,
            )
            assert stop.success
            assert "Interrupt" in stop.output or "Ctrl-C" in stop.output

            after = run_tool.execute(
                {"CommandLine": "echo unlocked_ok", "Cwd": "/tmp"},
                ctx,
            )
            assert after.success
            assert "unlocked_ok" in after.output
        finally:
            term.terminate()

    def test_send_command_input_async_interrupt(self):
        import asyncio

        from cortex.utils.terminal import StatefulTerminal

        term = StatefulTerminal(cwd="/tmp")
        try:
            ctx = ExecutionContext(shared_terminal=term)
            run_tool = RunCommandTool()
            asyncio.run(
                run_tool.async_execute(
                    {
                        "CommandLine": "sleep 25",
                        "Cwd": "/tmp",
                        "TimeoutSeconds": 1,
                    },
                    ctx,
                )
            )
            send_tool = SendCommandInputTool()
            stop = asyncio.run(
                send_tool.async_execute(
                    {"TerminalId": term.id, "Terminate": True},
                    ctx,
                )
            )
            assert stop.success
        finally:
            term.terminate()

    def test_send_command_input_invoked_via_tool_registry_like_engine(self):
        """Engine uses tool_registry.get_handler(name).execute(...); this must work."""
        from cortex.utils.terminal import StatefulTerminal

        # Imported later in this module (Feature 1 section); available at test runtime.
        registry = ToolRegistry()
        register_default_tools(registry)
        handler = registry.get_handler("send_command_input")
        assert handler is not None
        assert registry.get_tool("send_command_input") is handler

        term = StatefulTerminal(cwd="/tmp")
        try:
            ctx = ExecutionContext(shared_terminal=term)
            registry.get_handler("run_command").execute(
                {"CommandLine": "sleep 90", "Cwd": "/tmp", "TimeoutSeconds": 1},
                ctx,
            )
            result = handler.execute(
                {"TerminalId": term.id, "Terminate": True},
                ctx,
            )
            assert result.success
            assert "Interrupt" in result.output or "Ctrl-C" in result.output
        finally:
            term.terminate()

    def test_run_command_allows_workspace_delete(self, tmp_path):
        tool = RunCommandTool()
        doomed = tmp_path / "doomed.txt"
        doomed.write_text("bye")
        ctx = ExecutionContext(workspace_paths=[str(tmp_path)])

        result = tool.execute(
            {"CommandLine": f"rm -f {doomed}", "Cwd": str(tmp_path)},
            ctx,
        )

        assert result.success
        assert not doomed.exists()

    def test_run_command_blocks_delete_outside_workspace(self, tmp_path):
        tool = RunCommandTool()
        outside_path = "/tmp/definitely-outside-workspace"
        ctx = ExecutionContext(workspace_paths=[str(tmp_path)])

        result = tool.execute(
            {"CommandLine": f"rm -rf {outside_path}", "Cwd": str(tmp_path)},
            ctx,
        )

        assert not result.success
        assert "outside" in result.output.lower() and "workspace" in result.output.lower()

    def test_run_command_async_blocks_delete_outside_workspace(self, tmp_path):
        tool = RunCommandTool()
        ctx = ExecutionContext(workspace_paths=[str(tmp_path)])

        result = asyncio.run(
            tool.async_execute(
                {"CommandLine": "rm -rf /tmp/definitely-outside-workspace", "Cwd": str(tmp_path)},
                ctx,
            )
        )

        assert not result.success
        assert "outside" in result.output.lower() and "workspace" in result.output.lower()

    def test_run_command_bypasses_guard_on_pre_approved(self, tmp_path):
        from cortex.state.trajectory import CortexTrajectory
        from cortex.tools.base import StepSource

        # 1. Simulate trajectory with ask_user_question followed by user input "1" (yes)
        traj = CortexTrajectory()
        
        ask_step = traj.create_step(
            StepType.ASK_USER_QUESTION,
            source=StepSource.MODEL
        )
        ask_step.arguments = {
            "Question": "是否允许执行命令: rm -rf /tmp/outside_path",
            "Options": ["是", "否"]
        }
        ask_step.mark_running()
        ask_step.mark_done("🤔 是否允许执行命令: rm -rf /tmp/outside_path\n  1. 是\n  2. 否")
        
        user_step = traj.create_step(
            StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT
        )
        user_step.mark_running()
        user_step.mark_done("1")
        
        class MockExecutor:
            def __init__(self, trajectory):
                self._trajectory = trajectory
            @property
            def trajectory(self):
                return self._trajectory
                
        executor = MockExecutor(traj)
        ctx = ExecutionContext(workspace_paths=[str(tmp_path)])
        ctx.metadata["executor"] = executor
        
        tool = RunCommandTool()
        args_res = tool._validate_args(
            {"CommandLine": "rm -rf /tmp/outside_path", "Cwd": str(tmp_path)},
            ctx
        )
        assert isinstance(args_res, tuple)
        assert args_res[0] == "rm -rf /tmp/outside_path"

    def test_spawn_background_watcher_sync_waiter_invokes_hook(self):
        import time
        from types import SimpleNamespace

        from cortex.utils.process_manager import spawn_background_watcher

        ctx = ExecutionContext()
        seen: dict[str, object] = {}

        async def hook(*, cmd_id, exit_code, cascade_id, agent_id):
            seen.update(
                {
                    "cmd_id": cmd_id,
                    "exit_code": exit_code,
                    "cascade_id": cascade_id,
                    "agent_id": agent_id,
                }
            )

        ctx.metadata["background_complete_hook"] = hook
        ctx.metadata["cascade_session"] = SimpleNamespace(
            cascade_id="cascade-1", agent_id="agent-1"
        )

        spawn_background_watcher(ctx, "cmd-abc", lambda: 0)
        deadline = time.time() + 2.0
        while time.time() < deadline and not seen:
            time.sleep(0.05)

        assert seen == {
            "cmd_id": "cmd-abc",
            "exit_code": 0,
            "cascade_id": "cascade-1",
            "agent_id": "agent-1",
        }

    def test_launch_command_sync_background_watcher_no_await_error(self, tmp_path):
        import logging
        import time
        from types import SimpleNamespace

        from cortex.utils.process_manager import launch_command_sync

        ctx = ExecutionContext(workspace_paths=[str(tmp_path)])
        ctx.metadata["cascade_session"] = SimpleNamespace(
            cascade_id="cascade-2", agent_id="agent-2"
        )
        notified: dict[str, int | None] = {}

        async def hook(*, cmd_id, exit_code, cascade_id, agent_id):
            notified["exit_code"] = exit_code

        ctx.metadata["background_complete_hook"] = hook

        logger = logging.getLogger("cortex.utils.process_manager")
        records: list[logging.LogRecord] = []

        class _Handler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        handler = _Handler()
        logger.addHandler(handler)
        try:
            cmd_id, is_bg, exit_code, _output = launch_command_sync(
                "sleep 0.15",
                str(tmp_path),
                0,
                ctx,
            )
            assert is_bg
            assert exit_code is None
            deadline = time.time() + 3.0
            while time.time() < deadline and "exit_code" not in notified:
                time.sleep(0.05)
        finally:
            logger.removeHandler(handler)

        assert notified.get("exit_code") == 0
        assert not any(
            "can't be used in 'await' expression" in r.getMessage()
            for r in records
        )
        assert cmd_id in ctx.background_processes


# ── Feature 2: Agent Tools ──

from cortex.tools.agent_tools import FinishTool, UpdatePlanTool
from cortex.tools.todo_tool import TodoWriteTool


class TestAgentTools:
    def test_finish(self):
        tool = FinishTool()
        result = tool.execute({"Message": "All done!"}, ExecutionContext())
        assert result.success
        assert result.metadata.get("is_finish")
        assert result.output == "All done!"

    def test_update_plan(self):
        tool = UpdatePlanTool()
        result = tool.execute({"Steps": [
            {"id": "1", "description": "Step one", "status": "completed"},
            {"id": "2", "description": "Step two", "status": "in_progress"},
        ]}, ExecutionContext())
        assert result.success
        assert "✅" in result.output
        assert "🔄" in result.output

    def test_todo_write_session(self):
        tool = TodoWriteTool()
        ctx = ExecutionContext()
        
        # Test adding a task
        r1 = tool.execute({"todos": [
            {"content": "Fix tests", "activeForm": "Fixing tests", "status": "pending"}
        ]}, ctx)
        assert r1.success
        assert "[1]" in r1.output
        assert "Fix tests" in r1.output
        
        # Test updating to completed and adding another
        r2 = tool.execute({"todos": [
            {"content": "Fix tests", "activeForm": "Fixing tests", "status": "completed"},
            {"content": "Write new feature", "activeForm": "Writing new feature", "status": "in_progress"}
        ]}, ctx)
        assert r2.success
        assert "✅" in r2.output
        assert "⏳" in r2.output
        assert "Writing new feature" in r2.output
        assert r2.metadata.get("todo_list")
        
        # Test clearing list
        r3 = tool.execute({"todos": []}, ctx)
        assert r3.success
        assert "empty" in r3.output.lower()


# ── Feature 4: Memory Types ──

from cortex.memory.types import MemoryActionType, MemorySource, MemoryTrigger


class TestMemoryTypes:
    def test_sources(self):
        assert MemorySource.CASCADE.value == "cascade"
        assert MemorySource.USER.value == "user"
        assert MemorySource.AUTO_CASCADE.value == "auto_cascade"

    def test_triggers(self):
        assert MemoryTrigger.ALWAYS_ON.value == "always_on"
        assert MemoryTrigger.GLOB.value == "glob"
        assert MemoryTrigger.MODEL_DECISION.value == "model_decision"


# ── Feature 4: Memory (Unified SQLite) ──

from cortex.memory.manager import MemoryManager


# (旧 TestMemoryStore 和 TestMemoryManager 测试已移除，它们依赖已删除的 store.py)




class TestCoreMemory:
    """Tests for Core Memory (Letta-style always-in-context agent blocks)."""

    def test_append_and_get(self):
        from cortex.memory.core_memory import CoreMemory
        cm = CoreMemory()
        cm.append("human", "Prefers Chinese")
        assert "Prefers Chinese" in cm.get_block("human")

    def test_append_multiple(self):
        from cortex.memory.core_memory import CoreMemory
        cm = CoreMemory()
        cm.append("human", "Fact 1")
        cm.append("human", "Fact 2")
        content = cm.get_block("human")
        assert "Fact 1" in content
        assert "Fact 2" in content

    def test_replace(self):
        from cortex.memory.core_memory import CoreMemory
        cm = CoreMemory()
        cm.append("project", "Python 3.9")
        rev = cm.get_block_revision("project")
        cm.replace("project", "Python 3.9", "Python 3.10", expected_revision=rev)
        assert "Python 3.10" in cm.get_block("project")
        assert "Python 3.9" not in cm.get_block("project")

    def test_replace_not_found(self):
        from cortex.memory.core_memory import CoreMemory
        cm = CoreMemory()
        cm.append("human", "Hello")
        with pytest.raises(ValueError, match="not found"):
            cm.replace("human", "nonexistent", "new")

    def test_unknown_block(self):
        from cortex.memory.core_memory import CoreMemory
        cm = CoreMemory()
        with pytest.raises(ValueError, match="Unknown block"):
            cm.append("unknown_block", "data")

    def test_render_empty(self):
        from cortex.memory.core_memory import CoreMemory
        cm = CoreMemory()
        assert cm.render() == ""

    def test_render_with_content(self):
        from cortex.memory.core_memory import CoreMemory
        cm = CoreMemory()
        cm.append("human", "User info")
        rendered = cm.render()
        assert "<core_memory>" in rendered
        assert "[human]" in rendered
        assert "User info" in rendered

    def test_char_limit(self):
        from cortex.memory.core_memory import CoreMemory, BLOCK_CHAR_LIMIT
        cm = CoreMemory()
        with pytest.raises(ValueError, match="exceed"):
            cm.append("human", "x" * (BLOCK_CHAR_LIMIT + 1))

    def test_persistence(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory
        path = str(tmp_path / "core_memory.json")
        cm1 = CoreMemory(storage_path=path)
        cm1.append("human", "Persistent fact")
        cm1.save()
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        assert payload["version"] == 2
        assert payload["blocks"]["human"] == "Persistent fact"
        assert payload["block_revisions"]["human"] == 1
        cm2 = CoreMemory(storage_path=path)
        assert "Persistent fact" in cm2.get_block("human")
        assert cm2.get_block_revision("human") == 1

    def test_replace_revision_mismatch(self):
        from cortex.memory.core_memory import CoreMemory
        cm = CoreMemory()
        cm.append("human", "Hello")
        stale_revision = cm.get_block_revision("human")
        cm.append("human", "World")
        with pytest.raises(ValueError, match="Revision mismatch"):
            cm.replace("human", "Hello", "Hi", expected_revision=stale_revision)



class TestMemoryRuntimeWiring:
    def test_agent_initializes_core_memory(self, monkeypatch):
        from cortex.config import CascadeConfig
        from cortex.core.engine import CascadeExecutor, register_default_tools
        from cortex.memory.runtime import build_memory_manager
        from cortex.tools.registry import ToolRegistry

        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        config = CascadeConfig.from_env()
        config.max_invocations = 5

        registry = ToolRegistry()
        register_default_tools(registry)
        memory_manager = build_memory_manager(config)

        agent = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=memory_manager,
        )
        assert agent.memory_manager is not None
        assert agent.memory_manager.core_memory is not None


# ── Feature 1: Trajectory ──

from cortex.state.trajectory import (
    CortexTrajectory, CortexTrajectoryStep, TerminationReason, TrajectoryType,
)
from cortex.tools.base import StepSource


class TestTrajectory:
    def test_create_step(self):
        traj = CortexTrajectory()
        step = traj.create_step(StepType.VIEW_FILE, source=StepSource.MODEL)
        assert step.step_number == 1
        assert step.step_type == StepType.VIEW_FILE
        assert len(traj) == 1

    def test_step_lifecycle(self):
        step = CortexTrajectoryStep(step_type=StepType.RUN_COMMAND)
        assert step.status == StepStatus.PENDING
        step.mark_running()
        assert step.status == StepStatus.RUNNING
        assert step.started_at > 0
        step.mark_done("output")
        assert step.status == StepStatus.DONE
        assert step.output == "output"
        assert step.duration_ms >= 0

    def test_visible_steps_filter(self):
        traj = CortexTrajectory()
        traj.create_step(StepType.VIEW_FILE)
        traj.create_step(StepType.CHECKPOINT)  # internal
        traj.create_step(StepType.MEMORY)       # internal
        traj.create_step(StepType.RUN_COMMAND)
        visible = traj.get_visible_steps()
        assert len(visible) == 2
        assert all(s.step_type in (StepType.VIEW_FILE, StepType.RUN_COMMAND) for s in visible)

    def test_stats(self):
        traj = CortexTrajectory()
        tc = ToolCall.create("view_file", {})
        traj.create_step(StepType.VIEW_FILE, tool_call=tc)
        traj.create_step(StepType.VIEW_FILE, tool_call=tc)
        assert traj.stats.total_steps == 2
        assert traj.stats.tool_calls == 2
        assert traj.stats.tool_usage.get("view_file") == 2

    def test_checkpoint_save_load(self, tmp_path):
        traj = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        step = traj.create_step(StepType.VIEW_FILE)
        tool_call = ToolCall(
            id="call_checkpoint_test",
            type="function",
            function=FunctionCall("view_file", '{"path": "demo.txt"}'),
        )
        step.mark_running()
        step.mark_done("file content")
        step.assistant_message = ChatMessage.assistant(
            content="I'll view the file",
            tool_calls=[tool_call],
        )
        step.tool_message = ChatMessage.tool_result(tool_call.id, "file content")
        traj.termination_reason = TerminationReason.FINISH_TOOL

        path = str(tmp_path / "checkpoint.json")
        traj.save_checkpoint(path)
        assert os.path.exists(path)

        restored = CortexTrajectory.load_checkpoint(path)
        assert restored.id == traj.id
        assert restored.type == TrajectoryType.CASCADE
        assert len(restored) == 1
        assert restored.steps[0].output == "file content"
        assert restored.steps[0].assistant_message is not None
        assert restored.steps[0].assistant_message.content == "I'll view the file"
        assert restored.steps[0].assistant_message.tool_calls is not None
        assert restored.steps[0].assistant_message.tool_calls[0].id == tool_call.id
        assert restored.steps[0].tool_message is not None
        assert restored.steps[0].tool_message.content == "file content"
        assert restored.steps[0].tool_message.tool_call_id == tool_call.id
        assert restored.termination_reason == TerminationReason.FINISH_TOOL

    def test_build_message_history_survives_checkpoint_restore(self, tmp_path):
        traj = CortexTrajectory()
        step = traj.create_step(StepType.VIEW_FILE)
        tool_call = ToolCall(
            id="call_history_restore",
            type="function",
            function=FunctionCall("view_file", '{"path": "demo.txt"}'),
        )
        step.assistant_message = ChatMessage.assistant(
            content="I'll view the file",
            tool_calls=[tool_call],
        )
        step.tool_message = ChatMessage.tool_result(tool_call.id, "file content")

        path = str(tmp_path / "checkpoint.json")
        traj.save_checkpoint(path)
        restored = CortexTrajectory.load_checkpoint(path)

        messages = restored.build_message_history()
        assert len(messages) == 2
        assert messages[0].role == Role.ASSISTANT
        assert messages[0].content == "I'll view the file"
        assert messages[0].tool_calls is not None
        assert messages[0].tool_calls[0].id == tool_call.id
        assert messages[1].role == Role.TOOL
        assert messages[1].content == "file content"
        assert messages[1].tool_call_id == tool_call.id

    def test_build_message_history(self):
        traj = CortexTrajectory()
        step = traj.create_step(StepType.VIEW_FILE)
        step.assistant_message = ChatMessage.assistant(content="I'll view the file")
        step.tool_message = ChatMessage.tool_result("call_1", "file content")
        messages = traj.build_message_history()
        assert len(messages) == 2
        assert messages[0].role == Role.ASSISTANT
        assert messages[1].role == Role.TOOL

    def test_build_ui_messages_restores_recoverable_chat_state(self):
        traj = CortexTrajectory()

        user_step = traj.create_step(
            StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        user_step.mark_done("Help me inspect this screenshot")
        user_step.metadata = {
            "images": [
                {
                    "mime": "image/png",
                    "base64": "YWJj",
                },
            ],
        }

        tool_call = ToolCall.create(
            "ask_user_question",
            {
                "Question": "Which fix should I apply?",
                "Options": ["Patch A", "Patch B"],
            },
        )
        assistant = ChatMessage.assistant(
            tool_calls=[tool_call],
            reasoning_content="Need a product decision before editing.",
        )
        step = traj.create_step(
            StepType.ASK_USER_QUESTION,
            source=StepSource.MODEL,
            tool_call=tool_call,
            arguments=tool_call.function.parsed_arguments(),
        )
        step.assistant_message = assistant
        step.metadata = {
            "awaiting_answer": True,
            "question": "Which fix should I apply?",
            "options": ["Patch A", "Patch B"],
        }
        step.mark_done("🤔 Which fix should I apply?")

        messages = traj.build_ui_messages()

        assert len(messages) == 2
        assert messages[0]["role"] == "user"
        assert messages[0]["content"] == "Help me inspect this screenshot"
        assert messages[0]["attachments"] == ["data:image/png;base64,YWJj"]

        assert messages[1]["role"] == "assistant"
        assert messages[1]["thoughts"] == ["Need a product decision before editing."]
        assert messages[1]["pendingQuestion"] == "Which fix should I apply?"
        assert messages[1]["pendingOptions"] == ["Patch A", "Patch B"]
        assert len(messages[1]["steps"]) == 1
        assert messages[1]["steps"][0]["toolType"] == "ask_user_question"
        assert messages[1]["steps"][0]["status"] == 3

    def test_trim_incomplete_tail_for_recovery_removes_dangling_tool_call_batch(self):
        traj = CortexTrajectory()
        user_step = traj.create_step(
            StepType.USER_INPUT,
            source=StepSource.USER_EXPLICIT,
        )
        user_step.mark_done("finish the task")

        call_a = ToolCall.create("view_file", {"AbsolutePath": "/tmp/a.txt"})
        call_b = ToolCall.create("run_command", {"CommandLine": "echo hi", "Cwd": "/tmp"})
        assistant = ChatMessage.assistant(
            tool_calls=[call_a, call_b],
        )

        step_a = traj.create_step(
            StepType.VIEW_FILE,
            source=StepSource.MODEL,
            tool_call=call_a,
            arguments=call_a.function.parsed_arguments(),
        )
        step_a.assistant_message = assistant
        step_a.mark_done("file content")
        step_a.tool_message = ChatMessage.tool_result(call_a.id, "file content")

        step_b = traj.create_step(
            StepType.RUN_COMMAND,
            source=StepSource.MODEL,
            tool_call=call_b,
            arguments=call_b.function.parsed_arguments(),
        )
        step_b.assistant_message = assistant
        step_b.mark_running()

        removed = traj.trim_incomplete_tail_for_recovery()
        messages = traj.build_message_history()

        assert removed == 2
        assert len(traj.steps) == 1
        assert len(messages) == 1
        assert messages[0].role == Role.USER
        assert messages[0].content == "finish the task"

    def test_compacts_old_step_payloads(self):
        traj = CortexTrajectory(retain_full_steps=2, compact_text_chars=40)
        large_output = "x" * 120

        step1 = traj.create_step(StepType.RUN_COMMAND)
        step1.mark_done(large_output)
        step1.tool_message = ChatMessage.tool_result("call_1", large_output)

        step2 = traj.create_step(StepType.RUN_COMMAND)
        step2.mark_done("still retained")
        step2.tool_message = ChatMessage.tool_result("call_2", "still retained")

        traj.create_step(StepType.RUN_COMMAND)

        assert "trajectory compacted output" in step1.output
        assert step1.tool_message is not None
        assert "trajectory compacted tool_message" in step1.tool_message.content
        assert step1.metadata["payload_compacted"] is True
        assert step2.output == "still retained"

    def test_keeps_old_user_inputs_full(self):
        traj = CortexTrajectory(retain_full_steps=1, compact_text_chars=40)
        user_step = traj.create_step(StepType.USER_INPUT, source=StepSource.USER_EXPLICIT)
        user_step.mark_done("important user message " * 10)

        traj.create_step(StepType.RUN_COMMAND)

        assert user_step.output == "important user message " * 10


class CompactionMockLLM:
    def __init__(self, summaries: list[str]):
        self.summaries = list(summaries)
        self.calls = 0

    def request_chat_completion(self, messages, model="", temperature=0.0):
        summary = self.summaries[min(self.calls, len(self.summaries) - 1)]
        self.calls += 1
        return SimpleNamespace(message=ChatMessage.assistant(content=summary))

    async def request_chat_completion_async(self, messages, model="", temperature=0.0):
        summary = self.summaries[min(self.calls, len(self.summaries) - 1)]
        self.calls += 1
        return SimpleNamespace(message=ChatMessage.assistant(content=summary))


class TestContextCompaction:
    def _build_messages(self):
        old_messages = [ChatMessage.user("old-context " + ("x" * 300)) for _ in range(2)]
        recent_messages = [ChatMessage.user("recent-context " + ("y" * 80)) for _ in range(10)]
        return old_messages + recent_messages

    def test_truncate_messages_recompacts_summary_to_fit_budget(self):
        llm = CompactionMockLLM(
            summaries=[
                "verbose summary " * 40,
                "tight summary with key facts only",
            ]
        )

        result, stats = truncate_messages(
            self._build_messages(),
            max_tokens=400,
            max_output_tokens=100,
            llm_client=llm,
        )

        assert stats.compacted
        assert stats.final_tokens <= 300
        assert llm.calls == 2
        assert any(
            msg.role == Role.SYSTEM
            and msg.content
            and "[CONTEXT SUMMARY" in msg.content
            for msg in result
        )
        assert all(
            not (msg.role == Role.SYSTEM and msg.content and "[Context truncated" in msg.content)
            for msg in result
        )

    def test_truncate_messages_async_recompacts_summary_to_fit_budget(self):
        llm = CompactionMockLLM(
            summaries=[
                "verbose summary " * 40,
                "tight summary with key facts only",
            ]
        )

        result, stats = asyncio.run(
            truncate_messages_async(
                self._build_messages(),
                max_tokens=420,
                max_output_tokens=100,
                llm_client=llm,
            )
        )

        assert stats.compacted
        assert stats.final_tokens <= 320
        assert llm.calls >= 2
        assert any(
            msg.role == Role.SYSTEM
            and msg.content
            and "[CONTEXT SUMMARY" in msg.content
            for msg in result
        )


# ── Feature 1: Config ──

from cortex.config.settings import (
    AgentToolSet, CascadeConfig, CascadeRunStatus,
    CommandAutoExecution, HookAction, HookConfig, PlanMode,
)


class TestConfig:
    def test_default_config(self):
        cfg = CascadeConfig()
        assert cfg.model == "gpt-4o"
        assert cfg.max_invocations == 50
        assert cfg.tool_set == AgentToolSet.FULL

    def test_feature_flags(self):
        cfg = CascadeConfig()
        assert cfg.is_feature_enabled("CASCADE_ENABLE_MCP_TOOLS")
        assert not cfg.is_feature_enabled("CASCADE_AUTO_FIX_LINTS")
        assert not cfg.is_feature_enabled("NONEXISTENT_FLAG")

    def test_system_prompt_override(self):
        cfg = CascadeConfig()
        cfg.prompt.system_prompt_override = "Custom prompt"
        assert cfg.get_effective_system_prompt() == "Custom prompt"

    def test_system_prompt_override_still_layers_persona_mode_and_append(self):
        cfg = CascadeConfig()
        cfg.prompt.system_prompt_override = "Custom prompt"
        cfg.prompt.persona_prompt = "PROFILE"
        cfg.prompt.system_prompt_append = "REQUEST"
        assert cfg.get_effective_system_prompt(mode_prompt="MODE") == (
            "Custom prompt\n\nPROFILE\n\nMODE\n\nREQUEST"
        )

    def test_system_prompt_override_final_bypasses_persona_mode_and_append(self):
        cfg = CascadeConfig()
        cfg.prompt.system_prompt_override = "Custom prompt"
        cfg.prompt.system_prompt_override_is_final = True
        cfg.prompt.persona_prompt = "PROFILE"
        cfg.prompt.system_prompt_append = "REQUEST"
        assert cfg.get_effective_system_prompt(mode_prompt="MODE") == "Custom prompt"

    def test_system_prompt_prepend_append(self):
        cfg = CascadeConfig()
        cfg.prompt.system_prompt = "Base"
        cfg.prompt.system_prompt_prepend = "PREFIX"
        cfg.prompt.system_prompt_append = "SUFFIX"
        result = cfg.get_effective_system_prompt()
        assert result.startswith("PREFIX")
        assert "Base" in result
        assert result.endswith("SUFFIX")

    def test_persona_prompt_precedes_mode_and_append(self):
        cfg = CascadeConfig()
        cfg.prompt.system_prompt = "KERNEL"
        cfg.prompt.persona_prompt = "PROFILE"
        cfg.prompt.system_prompt_append = "REQUEST"
        result = cfg.get_effective_system_prompt(mode_prompt="MODE")
        assert result == "KERNEL\n\nPROFILE\n\nMODE\n\nREQUEST"

    def test_cortex_prompt_caching_returns_list(self):
        cfg = CascadeConfig()
        cfg.feature_flags["CORTEX_PROMPT_CACHING"] = True
        out = cfg.get_effective_system_prompt()
        assert isinstance(out, list)
        assert out[0]["type"] == "text"
        assert out[0].get("cache_control") == {"type": "ephemeral"}

    def test_cortex_prompt_caching_keeps_all_dynamic_sections(self, tmp_path):
        cfg = CascadeConfig()
        cfg.feature_flags["CORTEX_PROMPT_CACHING"] = True
        cfg.public_base_url = "http://from-request:9000"
        cfg.workspace_paths = [str(tmp_path)]
        (tmp_path / "CORTEX.md").write_text("LOCAL_DYNAMIC_RULES", encoding="utf-8")

        out = cfg.get_effective_system_prompt()

        assert isinstance(out, list)
        assert len(out) == 2
        assert "## Environment" in out[1]["text"]
        assert "### Media and remote client URLs" in out[1]["text"]
        assert "LOCAL_DYNAMIC_RULES" in out[1]["text"]

    def test_cortex_prompt_caching_keeps_persona_before_mode_and_append(self):
        cfg = CascadeConfig()
        cfg.feature_flags["CORTEX_PROMPT_CACHING"] = True
        cfg.prompt.persona_prompt = "PROFILE"
        cfg.prompt.system_prompt_append = "REQUEST"

        out = cfg.get_effective_system_prompt(mode_prompt="MODE")

        assert isinstance(out, list)
        assert len(out) == 2
        dynamic = out[1]["text"]
        assert dynamic.index("PROFILE") < dynamic.index("MODE") < dynamic.index("REQUEST")

    def test_final_system_prompt_override_skips_skills_memory_and_bridge(self, monkeypatch):
        from cortex.core.engine import CascadeExecutor
        from cortex.tools.registry import ToolRegistry

        class DummyMemoryManager:
            def __init__(self):
                self.called = False

            def inject_into_prompt(self, messages, **kwargs):
                self.called = True
                patched = list(messages)
                patched[0] = ChatMessage.system(str(patched[0].content) + "\n\nMEMORY")
                return patched

        monkeypatch.setattr(
            "cortex.extensions.skills.build_skills_prompt_section",
            lambda skills: "SKILLS_SECTION",
        )

        cfg = CascadeConfig()
        cfg.memory_enabled = True
        cfg.prompt.system_prompt_override = "FINAL_ONLY"
        cfg.prompt.system_prompt_override_is_final = True
        cfg.prompt.persona_prompt = "PROFILE"
        cfg.prompt.system_prompt_append = "APPEND"
        cfg.skills_paths = ["fake-skill"]

        memory = DummyMemoryManager()
        ex = CascadeExecutor(
            config=cfg,
            tool_registry=ToolRegistry(),
            memory_manager=memory,
        )
        ex._resolve_skills = lambda: ["fake-skill"]

        msgs = ex._build_prompt("hi", None)
        sys0 = next(m for m in msgs if m.role.value == "system")
        text = sys0.content if isinstance(sys0.content, str) else str(sys0.content)

        assert text == "FINAL_ONLY"
        assert "SKILLS_SECTION" not in text
        assert "BRIDGE_CONTEXT" not in text
        assert "MEMORY" not in text
        assert memory.called is False

    def test_final_system_prompt_override_async_skips_system_augmentations(self, monkeypatch):
        from cortex.core.engine import CascadeExecutor
        from cortex.tools.registry import ToolRegistry

        class DummyMemoryManager:
            def __init__(self):
                self.called = False

            def inject_into_prompt(self, messages, **kwargs):
                self.called = True
                return messages

        monkeypatch.setattr(
            "cortex.extensions.skills.build_skills_prompt_section",
            lambda skills: "SKILLS_SECTION",
        )

        cfg = CascadeConfig()
        cfg.memory_enabled = True
        cfg.prompt.token_target = 12345
        cfg.prompt.system_prompt_override = "FINAL_ONLY"
        cfg.prompt.system_prompt_override_is_final = True

        memory = DummyMemoryManager()
        ex = CascadeExecutor(
            config=cfg,
            tool_registry=ToolRegistry(),
            memory_manager=memory,
        )
        ex._resolve_skills = lambda: ["fake-skill"]

        msgs = asyncio.run(ex._build_prompt_async("hi", None))
        sys0 = next(m for m in msgs if m.role.value == "system")
        text = sys0.content if isinstance(sys0.content, str) else str(sys0.content)

        assert text == "FINAL_ONLY"
        assert "SKILLS_SECTION" not in text
        assert "BRIDGE_CONTEXT" not in text
        assert memory.called is False

    def test_hooks(self):
        fired = []
        cfg = CascadeConfig()
        cfg.hooks.append(HookConfig(
            action=HookAction.PRE_RUN_COMMAND,
            handler=lambda ctx: fired.append("fired"),
        ))
        assert cfg.fire_hook(HookAction.PRE_RUN_COMMAND)
        assert len(fired) == 1

    def test_hook_blocks(self):
        cfg = CascadeConfig()
        cfg.hooks.append(HookConfig(
            action=HookAction.PRE_RUN_COMMAND,
            handler=lambda ctx: False,
        ))
        assert not cfg.fire_hook(HookAction.PRE_RUN_COMMAND)

    def test_from_env(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        monkeypatch.setenv("LLM_MODEL", "claude-4-sonnet")
        # Clear higher-priority env vars that override OPENAI_API_KEY / LLM_MODEL
        monkeypatch.delenv("SILICON_API_KEY", raising=False)
        monkeypatch.delenv("SILICON_MODEL", raising=False)
        monkeypatch.delenv("OPENAI_MODEL", raising=False)
        monkeypatch.delenv("ACTIVE_PROVIDER", raising=False)
        cfg = CascadeConfig.from_env()
        assert cfg.api_key == "test-key"
        assert cfg.model == "claude-4-sonnet"

    def test_serialize(self):
        cfg = CascadeConfig()
        d = cfg.to_dict()
        assert d["model"] == "gpt-4o"
        assert "feature_flags" in d


# ── Feature 1: Engine (with mock LLM) ──

from cortex.core.engine import CascadeExecutor, register_default_tools
from cortex.llm.client import CompletionResult, CompletionUsage, LLMClient


class MockLLMClient(LLMClient):
    """Mock LLM that returns predefined responses."""
    def __init__(self, responses):
        super().__init__(
            api_key="mock",
            max_retries=2,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self._responses = list(responses)
        self._call_count = 0

    def create_chat_completion(self, messages, tools=None, **kwargs):
        if self._call_count >= len(self._responses):
            return CompletionResult(
                message=ChatMessage.assistant(content="Done."),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        resp = self._responses[self._call_count]
        self._call_count += 1
        return resp


class FlakyMockLLMClient(LLMClient):
    """Mock LLM that fails a few times before succeeding."""

    def __init__(self, failures_before_success: int, response: CompletionResult):
        super().__init__(
            api_key="mock",
            max_retries=3,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self.failures_before_success = failures_before_success
        self.response = response
        self.calls = 0

    def create_chat_completion(self, messages, tools=None, **kwargs):
        self.calls += 1
        if self.calls <= self.failures_before_success:
            raise TimeoutError("transient timeout")
        return self.response


class MemoryFlushMockLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self.memory_calls = 0
        self.compaction_calls = 0

    def _respond(self, messages):
        prompt = messages[0].content if messages else ""
        if "memory extraction system" in (prompt or ""):
            self.memory_calls += 1
            return CompletionResult(
                message=ChatMessage.assistant(
                    content='[{"content":"Project prefers targeted regression tests", "tags":["testing","workflow"]}]'
                ),
                usage=CompletionUsage(10, 10, 20),
                finish_reason="stop",
            )
        if "context compaction system" in (prompt or ""):
            self.compaction_calls += 1
            return CompletionResult(
                message=ChatMessage.assistant(
                    content=(
                        "## Conversation Context Summary\n\n"
                        "### User Goal\nKeep changes verified with targeted tests.\n\n"
                        "### Actions Taken\nCondensed earlier context.\n\n"
                        "### Current State\nSummary fits budget.\n\n"
                        "### Key Details\nTargeted regression tests are preferred."
                    )
                ),
                usage=CompletionUsage(10, 10, 20),
                finish_reason="stop",
            )
        return CompletionResult(
            message=ChatMessage.assistant(content="Done."),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )

    def create_chat_completion(self, messages, tools=None, **kwargs):
        return self._respond(messages)

    async def create_chat_completion_async(self, messages, tools=None, **kwargs):
        return self._respond(messages)


class RuntimeRetrievalMockLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self.last_messages = None

    def create_chat_completion(self, messages, tools=None, **kwargs):
        self.last_messages = messages
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        if (
            "<retrieved_memories>" in system_text
            and "Repository keeps API schemas under schemas/api" in system_text
        ):
            content = "The API schemas live in schemas/api."
        else:
            content = "I could not find the API schema location."
        return CompletionResult(
            message=ChatMessage.assistant(content=content),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class AutoSummaryScopeMockLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        if "memory extraction system" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(
                    content='[{"content":"Temporary migration keeps schemas under tmp/demo-schemas", "tags":["migration","schema"]}]'
                ),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        return CompletionResult(
            message=ChatMessage.assistant(
                content="I will keep that in mind for this migration."
            ),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class ImmediatePreferenceMockLLM(LLMClient):
    def __init__(self, extractor_delay: float = 0.45):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self.extractor_delay = extractor_delay

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        user_text = next(
            (str(msg.content) for msg in reversed(messages) if msg.role == Role.USER),
            "",
        )

        if "memory extraction system" in system_text:
            content = "[]"
        elif "You are reviewing a system log" in system_text:
            time.sleep(self.extractor_delay)
            content = "User prefers Chinese responses"
        elif "pricing page" in user_text.lower():
            if "User prefers Chinese responses" in system_text:
                content = "这是新的定价页说明。"
            else:
                content = "This is the pricing page explanation."
        else:
            content = "I will remember that."

        return CompletionResult(
            message=ChatMessage.assistant(content=content),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class ImmediateScopedPreferenceMockLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        user_text = next(
            (str(msg.content) for msg in reversed(messages) if msg.role == Role.USER),
            "",
        ).lower()

        if "memory extraction system" in system_text:
            content = "[]"
        elif "You are reviewing a system log" in system_text:
            content = "User prefers Chinese responses"
        elif "pricing page" in user_text:
            if "User prefers Chinese responses" in system_text:
                content = "这是新的定价页说明。"
            else:
                content = "This is the pricing page explanation."
        else:
            content = "I will remember that for this migration."

        return CompletionResult(
            message=ChatMessage.assistant(content=content),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class SameSessionContextualPreferenceMockLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        user_text = next(
            (str(msg.content) for msg in reversed(messages) if msg.role == Role.USER),
            "",
        ).lower()

        if "memory extraction system" in system_text:
            if "json" in user_text and "payload" in user_text:
                content = (
                    '[{"content":"User prefers JSON output for API payload summaries",'
                    ' "tags":["preference","format"]}]'
                )
            else:
                content = "[]"
        elif "You are reviewing a system log" in system_text:
            content = "NONE"
        elif "payload summary" in user_text:
            if "User prefers JSON output" in system_text:
                content = '{"payload":"ok"}'
            else:
                content = "payload summary in prose"
        elif "pricing page" in user_text:
            if "User prefers JSON output" in system_text:
                content = '{"summary":"pricing page"}'
            else:
                content = "pricing prose"
        else:
            content = "ack"

        return CompletionResult(
            message=ChatMessage.assistant(content=content),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class FutureYamlPreferenceMockLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        user_text = next(
            (str(msg.content) for msg in reversed(messages) if msg.role == Role.USER),
            "",
        ).lower()

        if "memory extraction system" in system_text:
            content = "[]"
        elif "You are reviewing a system log" in system_text:
            content = "NONE"
        elif "payload summary" in user_text:
            if "User prefers YAML output" in system_text:
                content = "format: yaml"
            else:
                content = "format: prose"
        else:
            content = "ack"

        return CompletionResult(
            message=ChatMessage.assistant(content=content),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class BehaviorWorkflowMockLLM(LLMClient):
    def __init__(self, source_file: str, test_file: str, workspace: str):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self._source_file = source_file
        self._test_file = test_file
        self._workspace = workspace
        self._responses = [
            CompletionResult(
                message=ChatMessage.assistant(
                    tool_calls=[
                        ToolCall.create("view_file", {"AbsolutePath": self._source_file})
                    ]
                ),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(
                    tool_calls=[
                        ToolCall.create(
                            "write_to_file",
                            {
                                "TargetFile": self._source_file,
                                "CodeContent": "VALUE = 2\n",
                                "Overwrite": True,
                            },
                        )
                    ]
                ),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(
                    tool_calls=[
                        ToolCall.create(
                            "run_command",
                            {
                                "CommandLine": f"pytest -q {self._test_file}",
                                "Cwd": self._workspace,
                            },
                        )
                    ]
                ),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(
                    tool_calls=[
                        ToolCall.create("finish", {"Message": "Done."})
                    ]
                ),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
        ]
        self._call_count = 0

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        if "memory extraction system" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="[]"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        if "You are reviewing a system log" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="NONE"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        if self._call_count >= len(self._responses):
            return CompletionResult(
                message=ChatMessage.assistant(content="Done."),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        response = self._responses[self._call_count]
        self._call_count += 1
        return response


class BehaviorPromptAwareLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self.main_system_text = ""

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        if "memory extraction system" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="[]"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        if "You are reviewing a system log" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="NONE"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        self.main_system_text = system_text
        if (
            "User usually inspects context before making changes." in system_text
            and "User usually verifies work before finishing." in system_text
        ):
            content = "I will inspect the relevant files first and verify the change before finishing."
        else:
            content = "I will just make the change."
        return CompletionResult(
            message=ChatMessage.assistant(content=content),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class BehaviorCaptureLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self.main_system_text = ""

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        if "memory extraction system" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="[]"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        if "You are reviewing a system log" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="NONE"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        self.main_system_text = system_text
        return CompletionResult(
            message=ChatMessage.assistant(content="ack"),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class QuestionFocusCaptureLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self.main_system_text = ""

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        user_text = next(
            (str(msg.content) for msg in reversed(messages) if msg.role == Role.USER),
            "",
        )
        if "memory extraction system" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="[]"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        if "You are reviewing a system log" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="NONE"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        self.main_system_text = system_text
        if "pricing page" in user_text.lower():
            content = "pricing prose"
        else:
            content = "ack"
        return CompletionResult(
            message=ChatMessage.assistant(content=content),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class BehaviorSearchWorkflowMockLLM(LLMClient):
    def __init__(self, source_file: str, test_file: str, workspace: str):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self._source_file = source_file
        self._test_file = test_file
        self._workspace = workspace
        self._call_count = 0

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        if "memory extraction system" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="[]"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        if "You are reviewing a system log" in system_text:
            return CompletionResult(
                message=ChatMessage.assistant(content="NONE"),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        responses = [
            CompletionResult(
                message=ChatMessage.assistant(
                    tool_calls=[
                        ToolCall.create(
                            "grep_search",
                            {"Query": "VALUE", "SearchPath": self._workspace},
                        )
                    ]
                ),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(
                    tool_calls=[
                        ToolCall.create(
                            "write_to_file",
                            {
                                "TargetFile": self._source_file,
                                "CodeContent": "VALUE = 2\n",
                                "Overwrite": True,
                            },
                        )
                    ]
                ),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(
                    tool_calls=[
                        ToolCall.create(
                            "run_command",
                            {
                                "CommandLine": f"pytest -q {self._test_file}",
                                "Cwd": self._workspace,
                            },
                        )
                    ]
                ),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(
                    tool_calls=[ToolCall.create("finish", {"Message": "Done."})]
                ),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
        ]
        if self._call_count >= len(responses):
            return CompletionResult(
                message=ChatMessage.assistant(content="Done."),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            )
        response = responses[self._call_count]
        self._call_count += 1
        return response


class OvergeneralizingSessionOnlySummaryMockLLM(LLMClient):
    def __init__(self):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )

    def create_chat_completion(self, messages, tools=None, **kwargs):
        system_text = "\n".join(
            str(msg.content) for msg in messages if msg.role == Role.SYSTEM
        )
        user_text = next(
            (str(msg.content) for msg in reversed(messages) if msg.role == Role.USER),
            "",
        ).lower()

        if "memory extraction system" in system_text:
            content = (
                '[{"content":"User prefers Chinese responses",'
                ' "tags":["preference","language"]}]'
            )
        elif "You are reviewing a system log" in system_text:
            content = "NONE"
        elif "pricing page" in user_text:
            if "User prefers Chinese responses" in system_text:
                content = "这是新的定价页说明。"
            else:
                content = "This is the pricing page explanation."
        else:
            content = "I will keep that in mind only for this migration."

        return CompletionResult(
            message=ChatMessage.assistant(content=content),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )


class TestEngine:
    def _make_executor(self, responses) -> CascadeExecutor:
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = False
        registry = ToolRegistry()
        register_default_tools(registry)
        mock_llm = MockLLMClient(responses)
        return CascadeExecutor(config=config, tool_registry=registry, llm_client=mock_llm)

    def _make_submit_executor(self, responses) -> CascadeExecutor:
        executor = self._make_executor(responses)
        executor.tool_registry.register(SubmitAlphaTool())
        return executor

    def test_simple_text_response(self):
        responses = [
            CompletionResult(
                message=ChatMessage.assistant(content="Hello! How can I help?"),
                usage=CompletionUsage(100, 20, 120),
                finish_reason="stop",
            )
        ]
        executor = self._make_executor(responses)
        result = executor.execute("Hi there")
        assert "Hello" in result
        assert executor.trajectory.termination_reason == TerminationReason.NO_TOOL_CALL

    def test_tool_call_then_finish(self, tmp_path):
        test_file = tmp_path / "test.txt"
        test_file.write_text("hello world\n")

        tc = ToolCall.create("view_file", {"AbsolutePath": str(test_file)})
        responses = [
            CompletionResult(
                message=ChatMessage.assistant(tool_calls=[tc]),
                usage=CompletionUsage(150, 30, 180),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(content="The file contains 'hello world'."),
                usage=CompletionUsage(200, 40, 240),
                finish_reason="stop",
            ),
        ]
        executor = self._make_executor(responses)
        result = executor.execute("Read the test file")
        assert "hello world" in result or "file contains" in result.lower()
        assert len(executor.trajectory) >= 2

    def test_finish_tool_terminates(self):
        tc = ToolCall.create("finish", {"Message": "All tasks complete!"})
        responses = [
            CompletionResult(
                message=ChatMessage.assistant(tool_calls=[tc]),
                usage=CompletionUsage(100, 10, 110),
                finish_reason="tool_calls",
            ),
        ]
        executor = self._make_executor(responses)
        result = executor.execute("Do something")
        assert result == "All tasks complete!"
        assert executor.trajectory.termination_reason == TerminationReason.FINISH_TOOL

    def test_max_invocations(self):
        tc = ToolCall.create("list_directory", {"DirectoryPath": "/tmp"})
        resp = CompletionResult(
            message=ChatMessage.assistant(tool_calls=[tc]),
            usage=CompletionUsage(50, 10, 60),
            finish_reason="tool_calls",
        )
        # Create infinite loop responses
        responses = [resp] * 10
        executor = self._make_executor(responses)
        executor.config.max_invocations = 3
        result = executor.execute("List /tmp forever")
        assert executor.trajectory.termination_reason == TerminationReason.MAX_INVOCATIONS

    def test_unknown_tool(self):
        tc = ToolCall.create("nonexistent_tool", {"arg": "val"})
        responses = [
            CompletionResult(
                message=ChatMessage.assistant(tool_calls=[tc]),
                usage=CompletionUsage(50, 10, 60),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(content="I see the error."),
                usage=CompletionUsage(80, 20, 100),
                finish_reason="stop",
            ),
        ]
        executor = self._make_executor(responses)
        result = executor.execute("Use unknown tool")
        # Should handle gracefully
        assert executor.trajectory is not None

    def test_execution_stats(self, tmp_path):
        test_file = tmp_path / "f.txt"
        test_file.write_text("data\n")
        tc = ToolCall.create("view_file", {"AbsolutePath": str(test_file)})
        responses = [
            CompletionResult(
                message=ChatMessage.assistant(tool_calls=[tc]),
                usage=CompletionUsage(100, 20, 120),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(content="Done."),
                usage=CompletionUsage(150, 30, 180),
                finish_reason="stop",
            ),
        ]
        executor = self._make_executor(responses)
        executor.execute("Read file")
        stats = executor.get_execution_stats()
        assert stats["total_prompt_tokens"] == 250
        assert stats["total_completion_tokens"] == 50

    def test_with_memory(self):
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(db_path=os.path.join(tempfile.mkdtemp(), 'test.db'))
        mem_mgr.create_memory("Always use Python 3.12", trigger=MemoryTrigger.ALWAYS_ON)

        mock_llm = MockLLMClient([
            CompletionResult(
                message=ChatMessage.assistant(content="OK, using Python 3.12!"),
                usage=CompletionUsage(100, 20, 120),
                finish_reason="stop",
            )
        ])
        executor = CascadeExecutor(
            config=config, tool_registry=registry,
            memory_manager=mem_mgr, llm_client=mock_llm,
        )
        result = executor.execute("Hello")
        assert "Python 3.12" in result or result  # Memory was injected into prompt

    def test_runtime_retrieval_injects_model_decision_memory(self):
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(db_path=os.path.join(tempfile.mkdtemp(), "test.db"))
        mem_mgr.create_memory(
            "Repository keeps API schemas under schemas/api",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.MODEL_DECISION,
            tags=["api", "schema"],
        )

        mock_llm = RuntimeRetrievalMockLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=mock_llm,
        )
        result = executor.execute("Where are API schemas kept?")

        assert "schemas/api" in result
        system_text = "\n".join(
            str(msg.content)
            for msg in (mock_llm.last_messages or [])
            if msg.role == Role.SYSTEM
        )
        assert "<retrieved_memories>" in system_text

    def test_executor_auto_summarize_scopes_memories_to_trajectory(self):
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(db_path=os.path.join(tempfile.mkdtemp(), "test.db"))

        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=AutoSummaryScopeMockLLM(),
        )
        executor._trajectory = CortexTrajectory(
            trajectory_id="conv-migration",
            trajectory_type=TrajectoryType.CASCADE,
        )

        executor.execute(
            "Remember this for the migration only: temporary migration keeps "
            "schemas under tmp/demo-schemas, and we only need it during this "
            "conversation."
        )

        memories = mem_mgr.get_all_memories(limit=10)

        assert [m.content for m in memories] == [
            "Temporary migration keeps schemas under tmp/demo-schemas"
        ]
        assert memories[0].conversation_id == "conv-migration"

    def test_executor_short_preference_is_available_in_next_session_immediately(self):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        llm = ImmediatePreferenceMockLLM()

        first = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )
        second = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        first.execute("Please answer in Chinese.")
        result = second.execute("Explain the pricing page")

        assert result == "这是新的定价页说明。"

    def test_executor_chinese_future_preference_is_available_in_next_session(self):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        llm = ImmediatePreferenceMockLLM()

        first = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )
        second = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        first.execute("以后都用中文。")
        result = second.execute("Explain the pricing page")

        assert result == "这是新的定价页说明。"

    def test_executor_chinese_future_contextual_format_preference_is_available_in_next_session(self):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        llm = FutureYamlPreferenceMockLLM()

        first = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )
        second = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        first.execute("以后 API payload summary 都用 YAML。")
        result = second.execute("Give me an API payload summary")

        assert result == "format: yaml"

    def test_executor_short_session_scoped_preference_does_not_leak(self):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        llm = ImmediateScopedPreferenceMockLLM()

        first = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )
        second = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        first.execute("For this migration only, please answer in Chinese.")
        result = second.execute("Explain the pricing page")

        assert result == "This is the pricing page explanation."

    def test_executor_colloquial_chinese_session_preference_applies_within_same_session(self):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        llm = ImmediateScopedPreferenceMockLLM()

        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        executor.execute("这次先用中文。")
        result = executor.execute("Explain the pricing page")

        assert result == "这是新的定价页说明。"

    def test_executor_colloquial_chinese_session_preference_does_not_leak(self):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        llm = ImmediateScopedPreferenceMockLLM()

        first = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )
        second = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        first.execute("这次先用中文。")
        result = second.execute("Explain the pricing page")

        assert result == "This is the pricing page explanation."

    def test_executor_same_session_scoped_contextual_preference_applies_only_when_relevant(self):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        llm = SameSessionContextualPreferenceMockLLM()

        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        executor.execute("For this migration only, return JSON for API payload summaries.")
        payload_result = executor.execute("Give me an API payload summary")
        pricing_result = executor.execute("Explain the pricing page")

        assert payload_result == '{"payload":"ok"}'
        assert pricing_result == "pricing prose"

    def test_executor_long_session_only_preference_does_not_leak_when_summary_overgeneralizes(self):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        llm = OvergeneralizingSessionOnlySummaryMockLLM()

        first = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )
        second = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        first.execute(
            "For this migration only, please answer in Chinese. "
            "This is temporary and only for this migration session because we are "
            "pairing with a Chinese-speaking teammate today. "
            "Do not keep this as my long-term preference after the migration is over."
        )
        result = second.execute("Explain the pricing page")

        assert result == "This is the pricing page explanation."

    def test_executor_long_session_only_preference_still_applies_within_same_session(self):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        llm = OvergeneralizingSessionOnlySummaryMockLLM()

        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        executor.execute(
            "For this migration only, please answer in Chinese. "
            "This is temporary and only for this migration session because we are "
            "pairing with a Chinese-speaking teammate today. "
            "Do not keep this as my long-term preference after the migration is over."
        )
        result = executor.execute("Explain the pricing page")

        assert result == "这是新的定价页说明。"

    def test_executor_repeated_workflow_promotes_behavior_habits(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        source_file = tmp_path / "calculator.py"
        source_file.write_text("VALUE = 1\n", encoding="utf-8")
        test_file = tmp_path / "test_calculator.py"
        test_file.write_text(
            "from calculator import VALUE\n\n\ndef test_value():\n    assert VALUE == 2\n",
            encoding="utf-8",
        )

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )

        for _ in range(2):
            source_file.write_text("VALUE = 1\n", encoding="utf-8")
            executor = CascadeExecutor(
                config=config,
                tool_registry=registry,
                memory_manager=mem_mgr,
                llm_client=BehaviorWorkflowMockLLM(
                    str(source_file),
                    str(test_file),
                    str(tmp_path),
                ),
            )
            result = executor.execute("Update the calculator and verify it.")
            assert result == "Done."

        activated = [m.content for m in mem_mgr.get_activated_memories()]
        all_memories = {m.content: m for m in mem_mgr.get_all_memories(limit=20)}

        assert "User usually inspects context before making changes." in activated
        assert "User usually verifies work before finishing." in activated
        assert "User often works through multi-step tool-assisted workflows." in all_memories
        assert (
            all_memories["User often works through multi-step tool-assisted workflows."].trigger
            == MemoryTrigger.MODEL_DECISION
        )

    def test_promoted_behavior_habits_are_injected_into_main_prompt(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )
        mem_mgr.record_behavior_observation(
            "User usually inspects context before making changes.",
            tags=["behavior", "workflow", "inspection"],
        )
        mem_mgr.record_behavior_observation(
            "User usually inspects context before making changes.",
            tags=["behavior", "workflow", "inspection"],
        )
        mem_mgr.record_behavior_observation(
            "User usually verifies work before finishing.",
            tags=["behavior", "workflow", "verification"],
        )
        mem_mgr.record_behavior_observation(
            "User usually verifies work before finishing.",
            tags=["behavior", "workflow", "verification"],
        )

        llm = BehaviorPromptAwareLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        result = executor.execute("Help me update another helper safely.")

        assert result == "I will inspect the relevant files first and verify the change before finishing."
        assert "User usually inspects context before making changes." in llm.main_system_text
        assert "User usually verifies work before finishing." in llm.main_system_text

    def test_behavior_habits_are_not_injected_for_non_action_query(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            mem_mgr.record_behavior_observation(content, tags=tags)
            mem_mgr.record_behavior_observation(content, tags=tags)

        llm = BehaviorPromptAwareLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        result = executor.execute("Explain the pricing page architecture.")

        assert result == "I will just make the change."
        assert "User often searches the codebase before making changes." not in llm.main_system_text
        assert "User usually inspects context before making changes." not in llm.main_system_text
        assert "User usually verifies work before finishing." not in llm.main_system_text
        assert "User often verifies changes with terminal-based test commands." not in llm.main_system_text

    def test_irrelevant_auto_generated_always_on_notes_do_not_pollute_prompt(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )
        mem_mgr.create_memory(
            "User prefers Chinese responses",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["preference", "language"],
        )
        mem_mgr.create_memory(
            "Repository keeps API schemas under schemas/api",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["api", "schema"],
        )
        mem_mgr.create_memory(
            "Sprint retro template lives in docs/retro-template.md",
            source=MemorySource.CASCADE,
            trigger=MemoryTrigger.ALWAYS_ON,
            tags=["docs", "retro"],
        )

        llm = BehaviorCaptureLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        executor.execute("Explain the pricing page")

        assert "User prefers Chinese responses" in llm.main_system_text
        assert "Repository keeps API schemas under schemas/api" not in llm.main_system_text
        assert "Sprint retro template lives in docs/retro-template.md" not in llm.main_system_text

    def test_behavior_habits_respect_explicit_no_change_or_test_request(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            mem_mgr.record_behavior_observation(content, tags=tags)
            mem_mgr.record_behavior_observation(content, tags=tags)

        llm = BehaviorCaptureLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        executor.execute("Please explain the likely fix, but do not change files or run tests.")

        assert "User often searches the codebase before making changes." not in llm.main_system_text
        assert "User usually inspects context before making changes." not in llm.main_system_text
        assert "User usually verifies work before finishing." not in llm.main_system_text
        assert "User often verifies changes with terminal-based test commands." not in llm.main_system_text

    def test_behavior_habits_skip_verification_when_user_says_no_tests(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            mem_mgr.record_behavior_observation(content, tags=tags)
            mem_mgr.record_behavior_observation(content, tags=tags)

        llm = BehaviorCaptureLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        executor.execute("Please update the helper, but do not run tests this time.")

        assert "User often searches the codebase before making changes." in llm.main_system_text
        assert "User usually inspects context before making changes." in llm.main_system_text
        assert "User usually verifies work before finishing." not in llm.main_system_text
        assert "User often verifies changes with terminal-based test commands." not in llm.main_system_text

    def test_behavior_habits_apply_for_where_to_look_query(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            mem_mgr.record_behavior_observation(content, tags=tags)
            mem_mgr.record_behavior_observation(content, tags=tags)

        llm = BehaviorCaptureLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        executor.execute("Just tell me where to look first, do not modify anything.")

        assert "User often searches the codebase before making changes." in llm.main_system_text
        assert "User usually inspects context before making changes." in llm.main_system_text
        assert "User usually verifies work before finishing." not in llm.main_system_text
        assert "User often verifies changes with terminal-based test commands." not in llm.main_system_text

    def test_behavior_habits_apply_for_chinese_where_to_look_query(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            mem_mgr.record_behavior_observation(content, tags=tags)
            mem_mgr.record_behavior_observation(content, tags=tags)

        llm = BehaviorCaptureLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        executor.execute("先告诉我该从哪里看，不要修改任何东西。")

        assert "User often searches the codebase before making changes." in llm.main_system_text
        assert "User usually inspects context before making changes." in llm.main_system_text
        assert "User usually verifies work before finishing." not in llm.main_system_text
        assert "User often verifies changes with terminal-based test commands." not in llm.main_system_text

    def test_behavior_habits_respect_short_chinese_no_test_reason_query(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )
        for content, tags in [
            ("User often searches the codebase before making changes.", ["behavior", "workflow", "code_search"]),
            ("User usually inspects context before making changes.", ["behavior", "workflow", "inspection"]),
            ("User usually verifies work before finishing.", ["behavior", "workflow", "verification"]),
            ("User often verifies changes with terminal-based test commands.", ["behavior", "workflow", "terminal_verification"]),
        ]:
            mem_mgr.record_behavior_observation(content, tags=tags)
            mem_mgr.record_behavior_observation(content, tags=tags)

        llm = BehaviorCaptureLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        executor.execute("不要测试，先告诉我原因。")

        assert "User often searches the codebase before making changes." not in llm.main_system_text
        assert "User usually inspects context before making changes." not in llm.main_system_text
        assert "User usually verifies work before finishing." not in llm.main_system_text
        assert "User often verifies changes with terminal-based test commands." not in llm.main_system_text

    def test_executor_repeated_memory_questions_are_retrieved_for_related_follow_up(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        first_llm = QuestionFocusCaptureLLM()
        second_llm = QuestionFocusCaptureLLM()

        first = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=first_llm,
        )
        second = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=second_llm,
        )

        first.execute("关键不是总结，关键是能不能调用起来，而不是每次都放进去。")
        first.execute("不要停留在 pytest 绿了，最最重要的是实际测试。")
        first.execute("用户的体验好是最最最重要的，我们的目标是长期记忆，让用户感知到好用。")

        second.execute("继续优化 memory，重点是实际测试、实际召回和用户体验。")

        assert (
            "User repeatedly asks whether memory is actually recalled at the right moment, not just stored."
            in second_llm.main_system_text
        )
        assert (
            "User asks for real-world validation instead of relying on synthetic test-only confidence."
            in second_llm.main_system_text
        )
        assert (
            "User is focused on whether long-term memory makes the product feel better with continued use."
            in second_llm.main_system_text
        )

    def test_question_focus_memories_do_not_pollute_unrelated_prompt(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        mem_mgr.record_question_observation(
            "User asks for real-world validation instead of relying on synthetic test-only confidence.",
            tags=["user_goal", "testing", "validation", "real"],
        )
        mem_mgr.record_question_observation(
            "User asks for real-world validation instead of relying on synthetic test-only confidence.",
            tags=["user_goal", "testing", "validation", "real"],
        )

        llm = QuestionFocusCaptureLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        result = executor.execute("Explain the pricing page")

        assert result == "pricing prose"
        assert (
            "User asks for real-world validation instead of relying on synthetic test-only confidence."
            not in llm.main_system_text
        )

    def test_question_focus_observations_do_not_recount_old_user_turns(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        tmpdir = tempfile.mkdtemp()
        mem_mgr = MemoryManager(
            db_path=os.path.join(tmpdir, "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tmpdir, "core.json")),
        )
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=QuestionFocusCaptureLLM(),
        )

        executor.execute("关键不是总结，关键是能不能调用起来，而不是每次都放进去。")
        executor.execute("继续。")
        executor.execute("再检查一遍。")

        stored = next(
            mem
            for mem in mem_mgr.get_all_memories(limit=20)
            if mem.content
            == "User repeatedly asks whether memory is actually recalled at the right moment, not just stored."
        )

        assert stored.metadata["question_observations"] == 1
        assert stored.trigger == MemoryTrigger.MODEL_DECISION

    def test_executor_repeated_search_workflow_promotes_search_and_terminal_verification_habits(self, tmp_path):
        from cortex.memory.core_memory import CoreMemory

        source_file = tmp_path / "calculator.py"
        source_file.write_text("VALUE = 1\n", encoding="utf-8")
        test_file = tmp_path / "test_calculator.py"
        test_file.write_text(
            "from calculator import VALUE\n\n\ndef test_value():\n    assert VALUE == 2\n",
            encoding="utf-8",
        )

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(
            db_path=os.path.join(tempfile.mkdtemp(), "test.db"),
            core_memory=CoreMemory(storage_path=os.path.join(tempfile.mkdtemp(), "core.json")),
        )

        for _ in range(2):
            source_file.write_text("VALUE = 1\n", encoding="utf-8")
            executor = CascadeExecutor(
                config=config,
                tool_registry=registry,
                memory_manager=mem_mgr,
                llm_client=BehaviorSearchWorkflowMockLLM(
                    str(source_file),
                    str(test_file),
                    str(tmp_path),
                ),
            )
            result = executor.execute("Find the bug, patch it, and verify the fix.")
            assert result == "Done."

        activated = [m.content for m in mem_mgr.get_activated_memories()]

        assert "User often searches the codebase before making changes." in activated
        assert "User often verifies changes with terminal-based test commands." in activated

    def test_pre_compaction_memory_flush_saves_important_info(self):
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        config.prompt.max_context_tokens = 220
        config.prompt.max_output_tokens = 60
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(db_path=os.path.join(tempfile.mkdtemp(), 'test.db'))
        llm = MemoryFlushMockLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        messages = [ChatMessage.system("System prompt")] + [
            ChatMessage.user("old important workflow note " + ("x" * 260))
            for _ in range(2)
        ] + [
            ChatMessage.user("recent context " + ("y" * 20))
            for _ in range(10)
        ]

        executor._apply_token_budget(messages)
        memories = mem_mgr.get_all_memories()

        assert llm.memory_calls == 1
        assert len(memories) == 1
        assert "targeted regression tests" in memories[0].content.lower()

        executor._apply_token_budget(messages)
        assert llm.memory_calls == 1

    def test_pre_compaction_memory_flush_async_saves_important_info(self):
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = True
        config.prompt.max_context_tokens = 220
        config.prompt.max_output_tokens = 60
        registry = ToolRegistry()
        register_default_tools(registry)
        mem_mgr = MemoryManager(db_path=os.path.join(tempfile.mkdtemp(), 'test.db'))
        llm = MemoryFlushMockLLM()
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=mem_mgr,
            llm_client=llm,
        )

        messages = [ChatMessage.system("System prompt")] + [
            ChatMessage.user("old important workflow note " + ("x" * 260))
            for _ in range(2)
        ] + [
            ChatMessage.user("recent context " + ("y" * 20))
            for _ in range(10)
        ]

        asyncio.run(executor._apply_token_budget_async(messages))
        memories = mem_mgr.get_all_memories()

        assert llm.memory_calls == 1
        assert len(memories) == 1
        assert "targeted regression tests" in memories[0].content.lower()

    def test_llm_retries_transient_failure(self):
        response = CompletionResult(
            message=ChatMessage.assistant(content="Recovered after retry."),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = False
        registry = ToolRegistry()
        register_default_tools(registry)
        flaky_llm = FlakyMockLLMClient(failures_before_success=2, response=response)
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            llm_client=flaky_llm,
        )

        result = executor.execute("hello")

        assert result == "Recovered after retry."
        assert flaky_llm.calls == 3

    def test_async_llm_retries_transient_failure(self):
        response = CompletionResult(
            message=ChatMessage.assistant(content="Recovered async."),
            usage=CompletionUsage(10, 5, 15),
            finish_reason="stop",
        )
        flaky_llm = FlakyMockLLMClient(failures_before_success=2, response=response)

        async def _run():
            return await flaky_llm.create_chat_completion_async(
                messages=[ChatMessage.user("hello")],
                stream=False,
            )

        result = asyncio.run(_run())

        assert result.message.content == "Recovered async."
        assert flaky_llm.calls == 3

    def test_execute_does_not_write_debug_dump_on_llm_failure(self, monkeypatch):
        attempted_paths: list[str] = []
        original_open = builtins.open

        def tracking_open(path, *args, **kwargs):
            attempted_paths.append(str(path))
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", tracking_open)
        failing_llm = FlakyMockLLMClient(
            failures_before_success=99,
            response=CompletionResult(
                message=ChatMessage.assistant(content="unused"),
                usage=CompletionUsage(1, 1, 2),
                finish_reason="stop",
            ),
        )
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = False
        config.llm_max_retries = 0
        registry = ToolRegistry()
        register_default_tools(registry)
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            llm_client=failing_llm,
        )

        result = executor.execute("hello")

        assert "transient timeout" in result
        assert executor.trajectory.termination_reason == TerminationReason.ERROR
        assert "/tmp/err_messages.json" not in attempted_paths

    def test_execute_async_does_not_write_debug_dump_on_llm_failure(self, monkeypatch):
        attempted_paths: list[str] = []
        original_open = builtins.open

        def tracking_open(path, *args, **kwargs):
            attempted_paths.append(str(path))
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", tracking_open)
        failing_llm = FlakyMockLLMClient(
            failures_before_success=99,
            response=CompletionResult(
                message=ChatMessage.assistant(content="unused"),
                usage=CompletionUsage(1, 1, 2),
                finish_reason="stop",
            ),
        )
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = False
        config.llm_max_retries = 0
        registry = ToolRegistry()
        register_default_tools(registry)
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            llm_client=failing_llm,
        )

        result = asyncio.run(executor.execute_async("hello"))

        assert "transient timeout" in result
        assert executor.trajectory.termination_reason == TerminationReason.ERROR
        assert "/tmp/err_messages.json" not in attempted_paths

    def test_execute_async_deep_copies_cleanup_config_snapshot(self, monkeypatch):
        from cortex.config.settings import CascadeConfig
        from cortex.core.engine import CascadeExecutor
        from cortex.tools.registry import ToolRegistry
        from cortex.state.trajectory import TerminationReason

        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.prompt.persona_prompt = "original persona"
        config.feature_flags["CASCADE_ENABLE_AUTOMATED_MEMORIES"] = True

        executor = CascadeExecutor(
            config=config,
            tool_registry=ToolRegistry(),
            llm_client=MockLLMClient([]),
        )

        captured: dict[str, object] = {}

        async def fake_run_loop_async(user_input, active_files):
            executor._trajectory.termination_reason = TerminationReason.NO_TOOL_CALL
            return "done"

        async def fake_cleanup(_executor, **kwargs):
            captured.update(kwargs)

        monkeypatch.setattr(executor, "_run_loop_async", fake_run_loop_async)
        monkeypatch.setattr(
            "cortex.core.turn_lifecycle.run_post_turn_cleanup_async",
            fake_cleanup,
        )

        async def run_case():
            result = await executor.execute_async("hello")
            assert result == "done"
            await asyncio.sleep(0)

        asyncio.run(run_case())

        assert captured["config"] is not executor.config
        assert captured["config"].prompt is not executor.config.prompt
        assert captured["config"].feature_flags is not executor.config.feature_flags

        executor.config.prompt.persona_prompt = "mutated persona"
        executor.config.feature_flags["CASCADE_ENABLE_AUTOMATED_MEMORIES"] = False

        assert captured["config"].prompt.persona_prompt == "original persona"
        assert captured["config"].feature_flags["CASCADE_ENABLE_AUTOMATED_MEMORIES"] is True

    def test_execute_async_resets_termination_reason_and_saves_checkpoint_before_loop(self, tmp_path, monkeypatch):
        from cortex.config.settings import CascadeConfig
        from cortex.core.engine import CascadeExecutor
        from cortex.tools.registry import ToolRegistry
        from cortex.state.trajectory import CortexTrajectory, TrajectoryType, TerminationReason

        config = CascadeConfig()
        config.checkpoint_enabled = True
        config.checkpoint_dir = str(tmp_path)
        config.session_id = "async-precheckpoint"

        executor = CascadeExecutor(
            config=config,
            tool_registry=ToolRegistry(),
            llm_client=MockLLMClient([]),
        )
        executor._trajectory = CortexTrajectory(trajectory_type=TrajectoryType.CASCADE)
        executor._trajectory.termination_reason = TerminationReason.FINISH_TOOL

        captured: dict[str, object] = {}

        async def fake_run_loop_async(user_input, active_files):
            checkpoint_path = tmp_path / "checkpoint_async-precheckpoint.json"
            captured["checkpoint_exists"] = checkpoint_path.exists()
            if checkpoint_path.exists():
                restored = CortexTrajectory.load_checkpoint(str(checkpoint_path))
                captured["checkpoint_reason"] = restored.termination_reason
                captured["checkpoint_last_output"] = restored.steps[-1].output
            executor._trajectory.termination_reason = TerminationReason.NO_TOOL_CALL
            return "done"

        monkeypatch.setattr(executor, "_run_loop_async", fake_run_loop_async)

        result = asyncio.run(executor.execute_async("resume this turn"))

        assert result == "done"
        assert captured["checkpoint_exists"] is True
        assert captured["checkpoint_reason"] == TerminationReason.UNSPECIFIED
        assert captured["checkpoint_last_output"] == "resume this turn"

    def test_all_tools_registered(self):
        registry = ToolRegistry()
        register_default_tools(registry)
        # Keep in sync with register_default_tools() in cortex/engine.py
        expected = [
            # File (8)
            "view_file", "write_to_file", "list_directory", "find",
            "replace_file_content", "view_file_outline", "view_content_chunk",
            "related_files",
            # Search (3)
            "grep_search", "search_web", "find_all_references",
            # Terminal (4)
            "run_command", "command_status", "send_command_input", "read_terminal",
            # Agent (7)
            "ask_user_question", "finish", "update_plan", "todo_write",
            "deep_think", "inform", "suggested_responses",
            # Code Analysis (5)
            "compile", "report_bugs",
            "git_commit", "lint_diff", "view_code_item",
            # IDE (1)
            # Testing & Deploy (3)
            "do_testing", "deploy_web_app", "check_deploy_status",
            # Memory (8: 2 core + 6 unified)
            "core_memory_append", "core_memory_replace",
            "memory_save", "memory_search", "memory_get",
            "memory_list", "memory_delete", "memory_import",
            # Utilities (6)
            "read_url_content", "clipboard", "read_notebook",
            "edit_notebook", "create_recipe", "proxy_web_server",
            # Multi-agent (3)
            "task_subagent", "get_subagent_result", "parallel_subagents",
            # Notifications (2)
            "notify_user", "notify_wechat",
            # Skills (1)
            "create_skill",
        ]
        for name in expected:
            assert registry.has_tool(name), f"Tool '{name}' not registered"
        assert len(registry) >= len(expected)

    def test_all_schemas_valid(self):
        registry = ToolRegistry()
        register_default_tools(registry)
        tools = registry.get_openai_tools()
        for t in tools:
            assert t["type"] == "function"
            assert "name" in t["function"]
            assert "description" in t["function"]
            assert "parameters" in t["function"]
            assert t["function"]["parameters"]["type"] == "object"
