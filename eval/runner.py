"""
Eval Runner — sandboxed agent execution for eval tasks.

Creates an isolated temporary workspace for each task, seeds files,
boots a real CascadeExecutor with real API credentials from .env,
runs the agent, and collects the trajectory + file system state.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from eval.evaluator import EvalResult
from eval.tasks.catalog import EvalTask

logger = logging.getLogger(__name__)


class EvalRunner:
    """Execute eval tasks in isolated sandboxes using the real Cortex engine."""

    def __init__(
        self,
        model: str | None = None,
        project_root: str | None = None,
    ) -> None:
        self.project_root = project_root or os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))
        )
        # Load .env from project root
        env_path = os.path.join(self.project_root, ".env")
        if os.path.isfile(env_path):
            load_dotenv(env_path, override=True)

        self.model = model or os.environ.get(
            "SILICON_DEFAULT_MODEL", "deepseek-ai/DeepSeek-V3.2"
        )

    def run_task(self, task: EvalTask) -> EvalResult:
        """Run a single eval task in a sandbox and return raw results."""
        sandbox = self._create_sandbox(task)
        logger.info(
            "▶ Running task %s [%s] (tier %d) in %s",
            task.id, task.name, task.tier, sandbox,
        )

        try:
            start_time = time.time()

            # Build executor
            executor = self._build_executor(task, sandbox)

            # Execute
            response_text = executor.execute(task.prompt)

            elapsed = time.time() - start_time

            # Collect trajectory data
            trajectory = executor.trajectory
            steps_data = [s.to_dict() for s in trajectory.steps] if trajectory else []
            stats_data = trajectory.stats.to_dict() if trajectory else {}
            termination = (
                trajectory.termination_reason.value
                if trajectory
                else "error"
            )

            logger.info(
                "  ✓ Task %s completed in %.1fs (%d steps, reason=%s)",
                task.id, elapsed, len(steps_data), termination,
            )

            return EvalResult(
                task=task,
                response_text=response_text,
                trajectory_steps=steps_data,
                trajectory_stats=stats_data,
                termination_reason=termination,
                sandbox_path=sandbox,
                latency_seconds=elapsed,
            )

        except Exception as e:
            elapsed = time.time() - start_time
            logger.error("  ✗ Task %s failed: %s", task.id, e, exc_info=True)
            return EvalResult(
                task=task,
                response_text="",
                trajectory_steps=[],
                trajectory_stats={},
                termination_reason="error",
                sandbox_path=sandbox,
                latency_seconds=elapsed,
                error=str(e),
            )

    def cleanup_sandbox(self, sandbox_path: str) -> None:
        """Remove sandbox directory."""
        if sandbox_path and os.path.isdir(sandbox_path) and "/tmp/" in sandbox_path:
            shutil.rmtree(sandbox_path, ignore_errors=True)
            logger.debug("Cleaned up sandbox: %s", sandbox_path)

    def _create_sandbox(self, task: EvalTask) -> str:
        """Create an isolated sandbox directory with seed files."""
        sandbox = tempfile.mkdtemp(prefix=f"eval_{task.name}_")

        # Write seed files
        for rel_path, content in task.seed_files.items():
            abs_path = os.path.join(sandbox, rel_path)
            os.makedirs(os.path.dirname(abs_path), exist_ok=True)
            with open(abs_path, "w", encoding="utf-8") as f:
                f.write(content)

        # Init git repo for git-related tasks
        if any(
            a.get("type") == "git_has_commits"
            for a in task.assertions
        ):
            subprocess.run(
                ["git", "init"],
                cwd=sandbox, capture_output=True, timeout=10,
            )
            subprocess.run(
                ["git", "add", "."],
                cwd=sandbox, capture_output=True, timeout=10,
            )
            subprocess.run(
                ["git", "commit", "-m", "Initial seed files"],
                cwd=sandbox, capture_output=True, timeout=10,
                env={**os.environ, "GIT_AUTHOR_NAME": "eval", "GIT_COMMITTER_NAME": "eval",
                     "GIT_AUTHOR_EMAIL": "eval@test", "GIT_COMMITTER_EMAIL": "eval@test"},
            )

        return sandbox

    def _build_executor(self, task: EvalTask, sandbox: str):
        """Build a CascadeExecutor configured for eval."""
        from cortex.config.settings import CascadeConfig
        from cortex.core.engine import CascadeExecutor, register_default_tools
        from cortex.tools.registry import ToolRegistry

        config = CascadeConfig.from_env()
        config.model = self.model
        config.workspace_paths = [sandbox]
        config.allowed_paths = [sandbox, "/tmp"]
        config.max_invocations = task.max_steps
        config.memory_enabled = False
        config.checkpoint_enabled = False
        config.log_level = "WARNING"

        # Ensure the config reads from .env properly
        if not config.api_key:
            config.api_key = os.environ.get("SILICON_API_KEY")
        if not config.api_base:
            config.api_base = os.environ.get("SILICON_API_BASE")

        registry = ToolRegistry()
        register_default_tools(registry)

        return CascadeExecutor(
            config=config,
            tool_registry=registry,
            memory_manager=None,
        )
