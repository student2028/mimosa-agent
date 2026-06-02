"""
TASK_SUBAGENT tool — Multi-Agent architecture.

Implements industry best practices from industry leading agents:

1. **Context Isolation** — Sub-agent has its own context window, not the parent's
2. **Result Compression** — Returns ≤2000 token summary, not raw output
3. **Model Selection** — Sub-agent can use a different (cheaper/faster) model
4. **Foreground/Background** — Sync (blocking) or async (non-blocking) execution

Architecture:
    Main Agent (Code mode, expensive model)
        │
        ├─ task_subagent(Task="...", RunMode="foreground")
        │      → blocks, returns compressed summary
        │
        ├─ task_subagent(Task="...", RunMode="background")
        │      → returns immediately, result retrieved later
        │
        ├─ task_subagent(Task="...", Model="gpt-4o-mini")
        │      → uses cheaper model for exploration
        ...
"""

from __future__ import annotations

import logging
import threading
import uuid
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

logger = logging.getLogger(__name__)

# Coordinator synthesis rule (Claude Code coordinator pattern): never lazy-delegate to sub-agents.
_SYNTHESIS_DISPATCH_RULES = (
    "\n\nCRITICAL DISPATCH RULES (Synthesis Principle):\n"
    "- You are the coordinator. When directing sub-agents, you MUST synthesize your "
    "understanding into the 'Task' prompt.\n"
    "- NEVER write lazy delegations like \"Based on your findings, fix the bug\" or "
    "\"Please fix the issue we discussed.\"\n"
    "- You MUST write highly specific prompts that prove you understand the context.\n"
    "- GOOD EXAMPLES: \"Fix the null pointer in src/auth.py:42. Add a null check before "
    "user.id access.\" or \"Read src/api/routes.py and find all occurrences of '/v1/users'.\""
)

# ── Defaults ──
DEFAULT_MODE = "ask"
DEFAULT_MAX_STEPS = 30
DEFAULT_TIMEOUT = 300        # 5 minutes
DEFAULT_MAX_RESULT_TOKENS = 2000  # Compress result to this size
DEFAULT_MEMORY = True

# ── Background task storage ──
_background_tasks: dict[str, dict] = {}
_background_lock = threading.Lock()


class TaskSubagentTool(Tool):
    """
    Launch an autonomous sub-agent to perform a task independently.

    Implements the orchestrator-worker pattern used by Claude Code and Cursor:
    - Each sub-agent has its own isolated context window
    - Results are compressed to avoid polluting the main agent's context
    - Sub-agents can use different (cheaper) models
    - Supports foreground (blocking) and background (async) execution
    """

    def tool_name(self) -> str:
        return "task_subagent"

    def tool_description(self) -> str:
        return (
            "Launch an autonomous sub-agent to perform a task independently. "
            "The sub-agent has its own isolated context window and returns a "
            "compressed summary of findings. Use this for: complex research, "
            "codebase analysis, multi-file investigation, or any task that "
            "benefits from independent focused execution.\n\n"
            "Capabilities:\n"
            "- Agent: use a preset agent config (e.g., 'explorer', 'researcher', 'reviewer')\n"
            "- Mode: 'ask' (read-only), 'plan' (read+analyze), 'verify' (read+run checks, no writes), 'code' (full)\n"
            "- Model: use a different model for the sub-agent (e.g., cheaper for exploration)\n"
            "- RunMode: 'foreground' (blocking, wait for result) or 'background' (async)\n"
            "- Results are automatically compressed to ~2000 tokens to keep "
            "your context clean.\n\n"
            "Built-in agents: explorer, researcher, reviewer.\n"
            "Custom agents can be defined in .cortex/agents/*.md files."
            + _SYNTHESIS_DISPATCH_RULES
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Task": {
                    "type": "string",
                    "description": (
                        "A clear, detailed description of what the sub-agent should do. "
                        "Be specific about what information or results you need."
                    ),
                },
                "Agent": {
                    "type": "string",
                    "description": (
                        "Name of a preset agent config. Built-in: 'explorer', "
                        "'researcher', 'reviewer'. Custom agents defined in "
                        ".cortex/agents/*.md. The preset provides default mode, "
                        "model, steps, timeout, and system prompt. "
                        "Explicit params override preset values."
                    ),
                },
                "Context": {
                    "type": "string",
                    "description": "Optional broader context for the sub-agent.",
                },
                "Mode": {
                    "type": "string",
                    "enum": ["ask", "plan", "verify", "code"],
                    "description": (
                        "'ask' = read-only (default, safest). "
                        "'plan' = read + deep analysis + shell read-only. "
                        "'verify' = adversarial verification: read + run tests/checks, no writes. "
                        "'code' = full capabilities."
                    ),
                },
                "Model": {
                    "type": "string",
                    "description": (
                        "Model name for the sub-agent (e.g., 'gpt-4o-mini', 'claude-3-haiku'). "
                        "Default: same as parent agent. Use cheaper/faster models for "
                        "exploration tasks to save tokens and cost."
                    ),
                },
                "RunMode": {
                    "type": "string",
                    "enum": ["foreground", "background"],
                    "description": (
                        "'foreground' (default): blocks until complete, returns result. "
                        "'background': returns immediately with a task_id, "
                        "retrieve result later with get_subagent_result."
                    ),
                },
                "FocusPaths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional file/directory paths to prioritize.",
                },
                "MaxSteps": {
                    "type": "integer",
                    "description": f"Max tool calls (default: {DEFAULT_MAX_STEPS}).",
                },
                "TimeoutSeconds": {
                    "type": "integer",
                    "description": f"Max execution time (default: {DEFAULT_TIMEOUT}s).",
                },
            },
            "required": ["Task"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        task = arguments.get("Task", "")
        agent_name = arguments.get("Agent", "")

        if not task:
            return StepResult.error_result(
                "Task description is required", StepType.TASK_SUBAGENT
            )

        # ── Load agent config preset ──
        agent_config = None
        config_prompt = ""
        if agent_name:
            agent_config = self._load_agent_config(agent_name, context)
            if agent_config:
                config_prompt = agent_config.system_prompt
                logger.info(f"Using agent preset: {agent_name}")
            else:
                return StepResult.error_result(
                    f"Unknown agent: '{agent_name}'. "
                    f"Available: {self._list_available_agents(context)}",
                    StepType.TASK_SUBAGENT,
                )

        # ── Merge: explicit args override preset ──
        mode = arguments.get("Mode") or (agent_config.mode if agent_config else DEFAULT_MODE)
        model = arguments.get("Model") or (agent_config.model if agent_config else "")
        run_mode = arguments.get("RunMode", "foreground")
        focus_paths = arguments.get("FocusPaths", [])
        max_steps = arguments.get("MaxSteps") or (agent_config.max_steps if agent_config else DEFAULT_MAX_STEPS)
        timeout = arguments.get("TimeoutSeconds") or (agent_config.timeout if agent_config else DEFAULT_TIMEOUT)
        task_context = arguments.get("Context", "")

        logger.info(
            f"Sub-agent: agent={agent_name or 'none'}, mode={mode}, "
            f"model={model or 'inherit'}, run_mode={run_mode}, "
            f"max_steps={max_steps}, task={task[:60]}..."
        )

        if run_mode == "background":
            return self._launch_background(
                task, task_context, mode, model, focus_paths,
                max_steps, timeout, context, config_prompt,
            )
        else:
            return self._run_foreground(
                task, task_context, mode, model, focus_paths,
                max_steps, timeout, context, config_prompt,
            )

    def _load_agent_config(self, name: str, context: ExecutionContext) -> Any:
        """Load agent config from registry, creating one if needed."""
        from cortex.tools.agent_config import create_agent_registry
        registry = context.get("agent_registry")
        if not registry:
            workspace_paths = []
            parent_config = context.get("config")
            if parent_config and hasattr(parent_config, "workspace_paths"):
                workspace_paths = parent_config.workspace_paths or []
            registry = create_agent_registry(workspace_paths)
        return registry.get(name)

    def _list_available_agents(self, context: ExecutionContext) -> str:
        """List available agent names."""
        from cortex.tools.agent_config import create_agent_registry
        registry = context.get("agent_registry")
        if not registry:
            workspace_paths = []
            parent_config = context.get("config")
            if parent_config and hasattr(parent_config, "workspace_paths"):
                workspace_paths = parent_config.workspace_paths or []
            registry = create_agent_registry(workspace_paths)
        return ", ".join(registry.list_names()) or "(none)"

    # ── Foreground (blocking) ──

    def _run_foreground(
        self, task: str, task_context: str, mode: str, model: str,
        focus_paths: list[str], max_steps: int, timeout: int,
        parent_context: ExecutionContext, config_prompt: str = "",
    ) -> StepResult:
        try:
            raw_result, steps_info = self._execute_subagent(
                task, task_context, mode, model, focus_paths,
                max_steps, timeout, parent_context, config_prompt,
            )

            # Compress result
            compressed = self._compress_result(task, raw_result, steps_info)

            return StepResult(
                output=compressed,
                step_type=StepType.TASK_SUBAGENT,
                metadata={
                    "task": task, "mode": mode,
                    "model": model or "inherited",
                    "run_mode": "foreground",
                    "steps": len(steps_info),
                    "raw_length": len(raw_result),
                    "compressed_length": len(compressed),
                },
            )
        except Exception as e:
            logger.error(f"Sub-agent failed: {e}", exc_info=True)
            return StepResult.error_result(
                f"Sub-agent failed: {e}", StepType.TASK_SUBAGENT
            )

    # ── Background (async) ──

    def _launch_background(
        self, task: str, task_context: str, mode: str, model: str,
        focus_paths: list[str], max_steps: int, timeout: int,
        parent_context: ExecutionContext, config_prompt: str = "",
    ) -> StepResult:
        task_id = f"subagent_{uuid.uuid4().hex[:8]}"

        with _background_lock:
            _background_tasks[task_id] = {
                "status": "running",
                "task": task,
                "result": None,
                "error": None,
            }

        def _worker():
            try:
                raw_result, steps_info = self._execute_subagent(
                    task, task_context, mode, model, focus_paths,
                    max_steps, timeout, parent_context, config_prompt,
                )
                compressed = self._compress_result(task, raw_result, steps_info)
                with _background_lock:
                    _background_tasks[task_id]["status"] = "done"
                    _background_tasks[task_id]["result"] = compressed
            except Exception as e:
                logger.error(f"Background sub-agent {task_id} failed: {e}")
                with _background_lock:
                    _background_tasks[task_id]["status"] = "error"
                    _background_tasks[task_id]["error"] = str(e)
            finally:
                with _background_lock:
                    _background_tasks[task_id].pop("executor", None)

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()

        return StepResult(
            output=(
                f"Background sub-agent launched.\n"
                f"**Task ID:** `{task_id}`\n"
                f"**Task:** {task[:100]}\n\n"
                f"Use `get_subagent_result` with this task_id to retrieve "
                f"the result when ready."
            ),
            step_type=StepType.TASK_SUBAGENT,
            metadata={
                "task_id": task_id, "task": task, "mode": mode,
                "model": model or "inherited", "run_mode": "background",
            },
        )

    # ── Core execution ──

    def _execute_subagent(
        self, task: str, task_context: str, mode: str, model: str,
        focus_paths: list[str], max_steps: int, timeout: int,
        parent_context: ExecutionContext, config_prompt: str = "",
    ) -> tuple[str, list[dict]]:
        """
        Run the sub-agent and return (raw_result, steps_info).
        """
        from cortex.config.settings import CascadeConfig
        from cortex.core.engine import CascadeExecutor
        from cortex.tools.registry import ToolRegistry

        # ── Build config ──
        config = CascadeConfig()
        parent_config = parent_context.get("config")
        if parent_config:
            config.api_key = parent_config.api_key
            config.api_base = parent_config.api_base
            config.model = parent_config.model  # default: inherit
            config.temperature = parent_config.temperature
            config.workspace_paths = parent_config.workspace_paths
            config.memory_enabled = parent_config.memory_enabled
            config.memory_file = parent_config.memory_file
            config.core_memory_file = getattr(parent_config, "core_memory_file", "")
            config.max_memories = parent_config.max_memories
            config.active_memory_limit = getattr(parent_config, "active_memory_limit", config.active_memory_limit)
            config.search_memory_limit = getattr(parent_config, "search_memory_limit", config.search_memory_limit)
            config.auto_memory_min_conversation_chars = getattr(
                parent_config,
                "auto_memory_min_conversation_chars",
                config.auto_memory_min_conversation_chars,
            )
            config.auto_memory_max_input_chars = getattr(
                parent_config,
                "auto_memory_max_input_chars",
                config.auto_memory_max_input_chars,
            )
            config.auto_memory_max_items = getattr(
                parent_config,
                "auto_memory_max_items",
                config.auto_memory_max_items,
            )
            config.feature_flags = dict(parent_config.feature_flags)
        else:
            import os
            config.api_key = os.environ.get("OPENAI_API_KEY", "")
            config.api_base = os.environ.get("OPENAI_API_BASE", "")
            config.workspace_paths = [os.getcwd()]

        # Override model if specified
        if model:
            config.model = model

        config.mode = mode
        config.max_invocations = max_steps
        config.total_timeout_seconds = timeout
        config.memory_enabled = DEFAULT_MEMORY if not parent_config else config.memory_enabled
        config.checkpoint_enabled = False

        # ── Build system prompt ──
        focus_section = ""
        if focus_paths:
            paths_str = "\n".join(f"  - {p}" for p in focus_paths)
            focus_section = f"\n\nFocus on these paths:\n{paths_str}"

        context_section = ""
        if task_context:
            context_section = f"\n\nContext: {task_context}"

        mode_instructions = {
            "ask": (
                "- Use read-only tools: view_file, list_directory, grep_search, "
                "find, view_code_item, search_web, read_url_content.\n"
                "- You CANNOT edit files or run commands."
            ),
            "plan": (
                "- Use read-only tools and deep_think for analysis.\n"
                "- You CANNOT edit files but can run safe read-only commands."
            ),
            "verify": (
                "- Read-only on the repo: no writes to project files; you may run "
                "tests, builds, curl, and checks via shell.\n"
                "- Try to break the implementation; end with VERDICT: PASS/FAIL/PARTIAL per parent prompt."
            ),
            "code": (
                "- You have FULL capabilities: read, write, search, execute.\n"
                "- Be careful and focused. Make only needed changes."
            ),
            "bughunter": (
                "- You have FULL capabilities: read, write, search, execute.\n"
                "- Reproduce failures with tests or a minimal script; read stderr/tracebacks; "
                "patch; re-run until green.\n"
                "- Do not use ask_user_question to offload debugging — fix and re-run.\n"
                "- Use todo_write to track hypotheses and completed fixes."
            ),
        }

        # Use config prompt if available, otherwise default
        if config_prompt:
            config.prompt.system_prompt_override = (
                f"{config_prompt}\n\n"
                f"## Task\n{task}{context_section}{focus_section}\n\n"
                f"## Constraints\n"
                f"{mode_instructions.get(mode, mode_instructions['ask'])}\n"
                f"- Provide a CONCISE structured report."
            )
            config.prompt.system_prompt_override_is_final = True
        else:
            config.prompt.system_prompt_override = (
                f"You are an autonomous sub-agent. Complete the task "
                f"thoroughly and return a clear, structured report.\n\n"
                f"## Task\n{task}{context_section}{focus_section}\n\n"
                f"## Instructions\n"
                f"{mode_instructions.get(mode, mode_instructions['ask'])}\n"
                f"- Be thorough but focused.\n"
                f"- Include specific file paths, line numbers, and code snippets.\n"
                f"- Provide a CONCISE structured report (not too long).\n"
                f"- End with actionable recommendations."
            )
            config.prompt.system_prompt_override_is_final = True

        # ── Run ──
        parent_registry = parent_context.get("tool_registry")
        registry = parent_registry if parent_registry else ToolRegistry()
        if parent_registry is None:
            from cortex.core.registration import register_configured_tools

            register_configured_tools(registry, config)
        memory_manager = parent_context.get("memory_manager")
        if config.memory_enabled and memory_manager is None:
            from cortex.memory.runtime import build_memory_manager

            memory_manager = build_memory_manager(config)

        logger.info(f"Sub-agent starting: mode='{mode}', model='{config.model}'")
        executor = CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=memory_manager,
        )

        parent_executor = parent_context.metadata.get("executor") if parent_context else None
        if parent_executor and hasattr(parent_executor, "child_executors"):
            parent_executor.child_executors.append(executor)

        try:
            result = executor.execute(task, active_files=focus_paths or None)
        finally:
            if parent_executor and hasattr(parent_executor, "child_executors") and executor in parent_executor.child_executors:
                parent_executor.child_executors.remove(executor)

        logger.info(f"Sub-agent done. Result: {len(result)} chars")

        # Collect step info
        steps_info = []
        if executor.trajectory:
            for step in executor.trajectory.get_visible_steps():
                if step.step_type != StepType.USER_INPUT:
                    steps_info.append({
                        "type": step.step_type.value,
                        "tool": (step.tool_call.function.name if step.tool_call else None) or "response",
                    })

        return result, steps_info

    # ── Result compression ──

    def _compress_result(
        self, task: str, raw_result: str, steps_info: list[dict],
    ) -> str:
        """
        Compress sub-agent output to ≤ DEFAULT_MAX_RESULT_TOKENS tokens.

        Strategy (from Cursor/Claude Code best practices):
        1. If result is already small enough, return as-is with metadata
        2. If too large, truncate intelligently:
           - Keep first ~60% (findings and structure)
           - Keep last ~20% (conclusions and recommendations)
           - Add "[...compressed...]" in the middle
        """
        from cortex.llm.context_window import estimate_tokens

        # Format steps summary
        steps_summary = ""
        if steps_info:
            step_lines = [f"  - [{s['type']}] {s['tool']}" for s in steps_info[:20]]
            if len(steps_info) > 20:
                step_lines.append(f"  - ... and {len(steps_info) - 20} more steps")
            steps_summary = "\n".join(step_lines)
        else:
            steps_summary = "  (no steps recorded)"

        # Build the full report
        mode_labels = {
            "ask": "🔍 Read-Only",
            "plan": "📋 Plan",
            "verify": "✅ Verify",
            "code": "⚡ Code",
        }
        header = (
            f"## Sub-Agent Report\n\n"
            f"**Task:** {task}\n"
            f"**Steps:** {len(steps_info)}\n\n"
            f"### Steps Taken\n{steps_summary}\n\n"
            f"### Findings\n"
        )

        full_report = header + raw_result
        token_count = estimate_tokens(full_report)

        # If small enough, return as-is
        if token_count <= DEFAULT_MAX_RESULT_TOKENS:
            return full_report

        # ── Intelligent compression ──
        logger.info(
            f"Compressing sub-agent result: {token_count} tokens "
            f"→ ~{DEFAULT_MAX_RESULT_TOKENS} tokens"
        )

        # Budget for the findings section (remove header overhead)
        header_tokens = estimate_tokens(header)
        findings_budget = DEFAULT_MAX_RESULT_TOKENS - header_tokens - 50  # margin

        if findings_budget <= 100:
            findings_budget = 500  # minimum

        # Split raw result into lines
        lines = raw_result.split("\n")
        total_lines = len(lines)

        if total_lines <= 5:
            # Very few lines — just character-truncate
            char_limit = findings_budget * 4  # rough token-to-char ratio
            truncated = raw_result[:char_limit] + "\n\n[... compressed ...]"
            return header + truncated

        # Keep first 60% and last 20% of lines
        head_end = int(total_lines * 0.6)
        tail_start = int(total_lines * 0.8)

        head_part = "\n".join(lines[:head_end])
        tail_part = "\n".join(lines[tail_start:])
        omitted = tail_start - head_end

        compressed_findings = (
            f"{head_part}\n\n"
            f"[... {omitted} lines compressed (original: {token_count} tokens) ...]\n\n"
            f"{tail_part}"
        )

        # Final safety check — if still too long, hard truncate
        final_report = header + compressed_findings
        final_tokens = estimate_tokens(final_report)
        if final_tokens > DEFAULT_MAX_RESULT_TOKENS * 1.5:
            char_limit = DEFAULT_MAX_RESULT_TOKENS * 4
            final_report = final_report[:char_limit] + "\n\n[... hard truncated ...]"

        return final_report


class GetSubagentResultTool(Tool):
    """
    Retrieve the result of a background sub-agent task.

    Used after launching a sub-agent with RunMode="background".
    """

    def tool_name(self) -> str:
        return "get_subagent_result"

    def tool_description(self) -> str:
        return (
            "Retrieve the result of a background sub-agent task. "
            "Use the task_id returned by task_subagent with RunMode='background'."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "TaskId": {
                    "type": "string",
                    "description": "The task_id from the background sub-agent launch.",
                },
            },
            "required": ["TaskId"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        task_id = arguments.get("TaskId", "")
        if not task_id:
            return StepResult.error_result(
                "TaskId is required", StepType.TASK_SUBAGENT
            )

        with _background_lock:
            entry = _background_tasks.get(task_id)

        if not entry:
            # List available task IDs
            with _background_lock:
                available = list(_background_tasks.keys())
            return StepResult.error_result(
                f"Unknown task_id: '{task_id}'. "
                f"Available: {available or '(none)'}",
                StepType.TASK_SUBAGENT,
            )

        status = entry["status"]

        if status == "running":
            return StepResult(
                output=(
                    f"Sub-agent `{task_id}` is still running.\n"
                    f"**Task:** {entry['task'][:100]}\n\n"
                    f"Try again in a few seconds."
                ),
                step_type=StepType.TASK_SUBAGENT,
                metadata={"task_id": task_id, "status": "running"},
            )
        elif status == "error":
            return StepResult.error_result(
                f"Sub-agent `{task_id}` failed: {entry['error']}",
                StepType.TASK_SUBAGENT,
            )
        else:  # done
            result = entry["result"]
            # Clean up
            with _background_lock:
                _background_tasks.pop(task_id, None)

            return StepResult(
                output=result,
                step_type=StepType.TASK_SUBAGENT,
                metadata={"task_id": task_id, "status": "done"},
            )


class ParallelSubagentTool(Tool):
    """
    Launch multiple sub-agents in parallel (fan-out/fan-in).

    Inspired by:
    - the ParallelCascadeExecutor (runs N rollouts concurrently)
    - Anthropic's orchestrator-worker pattern (Opus dispatches Sonnet workers)
    - Cursor's parallel background agents

    Use cases:
    1. Investigate multiple aspects of a codebase simultaneously
    2. Search across different directories/files in parallel
    3. Get different perspectives (e.g., security + performance review)
    4. Fan-out research across multiple topics
    """

    def tool_name(self) -> str:
        return "parallel_subagents"

    def tool_description(self) -> str:
        return (
            "Launch multiple sub-agents in PARALLEL. Each sub-agent runs "
            "independently with its own context window, and all results "
            "are collected and returned together.\n\n"
            "Use cases:\n"
            "- Investigate multiple aspects simultaneously\n"
            "- Search across different areas in parallel\n"
            "- Get multiple perspectives (security + performance)\n"
            "- Fan-out research across multiple topics\n\n"
            "Each sub-task can have its own Agent preset, Mode, and Model.\n"
            "Results are automatically compressed and merged."
            + _SYNTHESIS_DISPATCH_RULES
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "SubTasks": {
                    "type": "array",
                    "description": (
                        "List of sub-tasks to run in parallel. Each item is an object "
                        "with 'Task' (required), and optional 'Agent', 'Mode', 'Model', "
                        "'FocusPaths', 'MaxSteps', 'TimeoutSeconds'."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "Task": {
                                "type": "string",
                                "description": "Task description for this sub-agent.",
                            },
                            "Agent": {
                                "type": "string",
                                "description": "Optional preset name.",
                            },
                            "Mode": {
                                "type": "string",
                                "enum": ["ask", "plan", "verify", "code"],
                            },
                            "Model": {
                                "type": "string",
                                "description": "Optional model override.",
                            },
                            "FocusPaths": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "MaxSteps": {"type": "integer"},
                            "TimeoutSeconds": {"type": "integer"},
                        },
                        "required": ["Task"],
                    },
                },
                "MaxWorkers": {
                    "type": "integer",
                    "description": (
                        "Max parallel workers (default: number of subtasks, max 4). "
                        "Each worker is a separate sub-agent with its own context."
                    ),
                },
                "Context": {
                    "type": "string",
                    "description": "Shared context for all sub-agents.",
                },
            },
            "required": ["SubTasks"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        sub_tasks = arguments.get("SubTasks", [])
        max_workers = arguments.get("MaxWorkers", 0)
        shared_context = arguments.get("Context", "")

        if not sub_tasks:
            return StepResult.error_result(
                "SubTasks array is required and must not be empty",
                StepType.TASK_SUBAGENT,
            )

        n = len(sub_tasks)
        if max_workers <= 0:
            max_workers = min(n, 4)  # default: up to 4 parallel
        else:
            max_workers = min(max_workers, 8)  # hard cap

        logger.info(f"Parallel sub-agents: {n} tasks, {max_workers} workers")

        # Use TaskSubagentTool's core methods
        single_tool = TaskSubagentTool()

        # ── Fan-out: run all sub-tasks concurrently ──
        from concurrent.futures import ThreadPoolExecutor, as_completed

        results: dict[int, dict] = {}

        def _run_one(idx: int, sub_task: dict) -> tuple[int, dict]:
            task = sub_task.get("Task", "")
            agent_name = sub_task.get("Agent", "")
            mode = sub_task.get("Mode", DEFAULT_MODE)
            model = sub_task.get("Model", "")
            focus = sub_task.get("FocusPaths", [])
            steps = sub_task.get("MaxSteps", DEFAULT_MAX_STEPS)
            timeout = sub_task.get("TimeoutSeconds", DEFAULT_TIMEOUT)

            # Load agent config if specified
            config_prompt = ""
            if agent_name:
                agent_config = single_tool._load_agent_config(agent_name, context)
                if agent_config:
                    config_prompt = agent_config.system_prompt
                    if not sub_task.get("Mode"):
                        mode = agent_config.mode
                    if not sub_task.get("Model"):
                        model = agent_config.model
                    if not sub_task.get("MaxSteps"):
                        steps = agent_config.max_steps
                    if not sub_task.get("TimeoutSeconds"):
                        timeout = agent_config.timeout

            try:
                raw_result, steps_info = single_tool._execute_subagent(
                    task, shared_context, mode, model, focus,
                    steps, timeout, context, config_prompt,
                )
                compressed = single_tool._compress_result(task, raw_result, steps_info)
                return idx, {
                    "status": "success",
                    "task": task,
                    "agent": agent_name or "default",
                    "mode": mode,
                    "model": model or "inherited",
                    "steps": len(steps_info),
                    "result": compressed,
                }
            except Exception as e:
                logger.error(f"Parallel sub-agent #{idx} failed: {e}")
                return idx, {
                    "status": "error",
                    "task": task,
                    "agent": agent_name or "default",
                    "error": str(e),
                    "result": f"Error: {e}",
                }

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(_run_one, i, st): i
                for i, st in enumerate(sub_tasks)
            }
            for future in as_completed(futures):
                try:
                    idx, result = future.result()
                    results[idx] = result
                except Exception as e:
                    idx = futures[future]
                    results[idx] = {
                        "status": "error",
                        "task": sub_tasks[idx].get("Task", "?"),
                        "error": str(e),
                        "result": f"Error: {e}",
                    }

        # ── Fan-in: merge all results ──
        succeeded = sum(1 for r in results.values() if r.get("status") == "success")
        failed = n - succeeded

        parts = [
            f"## Parallel Sub-Agent Results\n\n"
            f"**Total:** {n} tasks | "
            f"**✅ Success:** {succeeded} | "
            f"**❌ Failed:** {failed}\n"
        ]

        for i in range(n):
            r = results.get(i, {"status": "error", "task": "?", "result": "Missing"})
            status_icon = "✅" if r.get("status") == "success" else "❌"
            parts.append(
                f"\n---\n\n"
                f"### {status_icon} Task {i + 1}: {r.get('task', '?')[:80]}\n\n"
                f"{r.get('result', 'No result')}\n"
            )

        merged = "\n".join(parts)

        return StepResult(
            output=merged,
            step_type=StepType.TASK_SUBAGENT,
            metadata={
                "total": n,
                "succeeded": succeeded,
                "failed": failed,
                "max_workers": max_workers,
            },
        )


TOOLS = [
    TaskSubagentTool(),
    GetSubagentResultTool(),
    ParallelSubagentTool(),
]
