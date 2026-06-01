"""Phase 5: token_target marathon budget + stop hooks."""

import asyncio
import textwrap
from pathlib import Path

import pytest

from cortex.config.settings import CascadeConfig
from cortex.core.engine import CascadeExecutor, register_default_tools
from cortex.extensions.hooks import format_hook_block_message, resolve_stop_hook_path, run_stop_hook
from cortex.llm.budget import (
    TOKEN_BUDGET_SYSTEM_INSTRUCTION,
    append_marathon_budget_to_messages,
    finish_blocked_user_nudge,
)
from cortex.llm.client import CompletionResult, CompletionUsage, LLMClient
from cortex.llm.message import ChatMessage, ToolCall
from cortex.tools.registry import ToolRegistry
from cortex.state.trajectory import TerminationReason


class SeqMockLLM(LLMClient):
    """Returns responses in order; repeats last if exhausted."""

    def __init__(self, responses: list[CompletionResult]):
        super().__init__(
            api_key="mock",
            max_retries=0,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        self._responses = list(responses)
        self._i = 0

    def create_chat_completion(self, messages, tools=None, **kwargs):
        idx = min(self._i, len(self._responses) - 1)
        self._i += 1
        return self._responses[idx]


def test_append_marathon_budget_injects_system_text():
    messages = [ChatMessage.system("Base.")]
    append_marathon_budget_to_messages(
        messages,
        target_total_tokens=500_000,
        used_prompt_tokens=10,
        used_completion_tokens=20,
        last_prompt_tokens=5,
        last_completion_tokens=6,
    )
    assert TOKEN_BUDGET_SYSTEM_INSTRUCTION in (messages[0].content or "")
    assert "500000" in (messages[0].content or "") or "500,000" in (messages[0].content or "")
    assert "30" in (messages[0].content or "")  # total 10+20


def test_finish_blocked_message():
    s = finish_blocked_user_nudge(100, 500_000)
    assert "100" in s
    assert "500000" in s or "500,000" in s


def test_stop_hook_script_blocks(tmp_path):
    hook = tmp_path / "cortex_hook.sh"
    hook.write_text(
        textwrap.dedent(
            """\
            #!/usr/bin/env bash
            echo "blocked main" >&2
            exit 1
            """
        )
    )
    hook.chmod(0o755)
    code, _o, err = run_stop_hook(
        ["/bin/bash", str(hook)],
        "git_commit",
        {"Message": "x"},
        workspace=str(tmp_path),
        timeout_seconds=5,
    )
    assert code != 0
    msg = format_hook_block_message(err)
    assert "Action Blocked by System Hook:" in msg
    assert "blocked main" in msg


def test_resolve_stop_hook_path(tmp_path):
    hook = tmp_path / "cortex_hook.sh"
    hook.write_text("#!/bin/bash\nexit 0\n")
    hook.chmod(0o755)
    p = resolve_stop_hook_path([str(tmp_path)])
    assert p and Path(p).samefile(hook)


class TestTokenTargetFinishGate:
    def test_finish_blocked_then_allowed(self, tmp_path):
        """Below floor: finish is rejected and loop continues; above floor: finish wins."""
        tc_finish = ToolCall.create("finish", {"Message": "Done with substantive answer here."})
        responses = [
            CompletionResult(
                message=ChatMessage.assistant(tool_calls=[tc_finish]),
                usage=CompletionUsage(100, 50, 150),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(tool_calls=[tc_finish]),
                usage=CompletionUsage(5000, 5000, 10000),
                finish_reason="tool_calls",
            ),
        ]
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = False
        config.prompt.token_target = 200
        config.prompt.token_target_floor_ratio = 0.8  # floor 160
        registry = ToolRegistry()
        register_default_tools(registry)
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            llm_client=SeqMockLLM(responses),
        )

        out = executor.execute("task")
        assert out == "Done with substantive answer here."
        assert executor.trajectory.termination_reason == TerminationReason.FINISH_TOOL
        # First finish blocked: synthetic user nudge step exists
        kinds = [s.step_type.value for s in executor.trajectory.steps]
        assert kinds.count("user_input") >= 2

    def test_system_prompt_contains_budget_when_target_set(self, tmp_path):
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = False
        config.prompt.token_target = 99999
        registry = ToolRegistry()
        register_default_tools(registry)
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            llm_client=SeqMockLLM(
                [
                    CompletionResult(
                        message=ChatMessage.assistant(content="ok"),
                        usage=CompletionUsage(1, 1, 2),
                        finish_reason="stop",
                    )
                ]
            ),
        )
        msgs = executor._build_prompt("hi", None)
        sys0 = msgs[0].content if isinstance(msgs[0].content, str) else str(msgs[0].content)
        assert TOKEN_BUDGET_SYSTEM_INSTRUCTION.split()[0] in sys0


class TestStopHookInEngine:
    def test_run_command_blocked_by_hook(self, tmp_path):
        hook = tmp_path / "cortex_hook.sh"
        hook.write_text(
            textwrap.dedent(
                """\
                #!/usr/bin/env bash
                if [[ "$CORTEX_TOOL_NAME" == "run_command" ]]; then
                  echo "no shell" >&2
                  exit 2
                fi
                exit 0
                """
            )
        )
        hook.chmod(0o755)

        tc = ToolCall.create(
            "run_command",
            {"CommandLine": "echo hi", "Cwd": str(tmp_path)},
        )
        responses = [
            CompletionResult(
                message=ChatMessage.assistant(tool_calls=[tc]),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
            CompletionResult(
                message=ChatMessage.assistant(content="I see the hook."),
                usage=CompletionUsage(10, 5, 15),
                finish_reason="stop",
            ),
        ]
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = False
        config.workspace_paths = [str(tmp_path)]
        registry = ToolRegistry()
        register_default_tools(registry)
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            llm_client=SeqMockLLM(responses),
        )

        out = executor.execute("run echo")
        assert "Action Blocked by System Hook:" in out or "hook" in out.lower()
        assert "no shell" in out or "hook" in out.lower()

    def test_async_path_stop_hook(self, tmp_path):
        hook = tmp_path / "cortex_hook.sh"
        hook.write_text("#!/usr/bin/env bash\nexit 0\n")
        hook.chmod(0o755)

        tc = ToolCall.create("finish", {"Message": "Final answer text here."})
        config = CascadeConfig()
        config.checkpoint_enabled = False
        config.memory_enabled = False
        config.workspace_paths = [str(tmp_path)]
        registry = ToolRegistry()
        register_default_tools(registry)
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            llm_client=SeqMockLLM(
                [
                    CompletionResult(
                        message=ChatMessage.assistant(tool_calls=[tc]),
                        usage=CompletionUsage(10, 5, 15),
                        finish_reason="tool_calls",
                    )
                ]
            ),
        )

        out = asyncio.run(executor.execute_async("x"))
        assert "Final" in out
