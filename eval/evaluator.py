"""
Eval Evaluator — assertion-based scoring engine.

Evaluates agent execution results against hard assertions.
No LLM judge — all scoring is deterministic and reproducible.

Scoring weights:
  - Correctness (50%): file content / command output assertions
  - Tool Usage  (20%): correct tools called, no unnecessary extras
  - Efficiency  (15%): step count and token usage
  - Robustness  (15%): no errors, normal termination
"""

from __future__ import annotations

import logging
import os
import py_compile
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any

from eval.tasks.catalog import EvalTask

logger = logging.getLogger(__name__)


@dataclass
class AssertionResult:
    """Result of a single assertion check."""
    assertion: dict[str, Any]
    passed: bool
    message: str = ""
    category: str = "correctness"  # correctness | tool_usage | efficiency | robustness


@dataclass
class EvalScore:
    """Computed score for a single eval task."""
    task_id: str
    task_name: str
    tier: int
    total_score: float = 0.0
    correctness_score: float = 0.0
    tool_usage_score: float = 0.0
    efficiency_score: float = 0.0
    robustness_score: float = 0.0
    assertion_results: list[AssertionResult] = field(default_factory=list)
    steps: int = 0
    total_tokens: int = 0
    latency_seconds: float = 0.0
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.total_score >= 60.0


@dataclass
class EvalResult:
    """Raw execution result collected from the runner."""
    task: EvalTask
    response_text: str
    trajectory_steps: list[dict]
    trajectory_stats: dict
    termination_reason: str
    sandbox_path: str
    latency_seconds: float = 0.0
    error: str | None = None


class Evaluator:
    """Assertion-based scoring engine for agent eval results."""

    # Scoring weights
    W_CORRECTNESS = 0.50
    W_TOOL_USAGE = 0.20
    W_EFFICIENCY = 0.15
    W_ROBUSTNESS = 0.15

    def evaluate(self, result: EvalResult) -> EvalScore:
        """Evaluate a single task result and produce a score."""
        score = EvalScore(
            task_id=result.task.id,
            task_name=result.task.name,
            tier=result.task.tier,
            steps=len(result.trajectory_steps),
            total_tokens=(
                result.trajectory_stats.get("prompt_tokens", 0)
                + result.trajectory_stats.get("completion_tokens", 0)
            ),
            latency_seconds=result.latency_seconds,
            error=result.error,
        )

        if result.error:
            score.error = result.error
            score.robustness_score = 0.0
            score.total_score = 0.0
            return score

        # Run all assertions
        assertion_results = []
        for assertion in result.task.assertions:
            ar = self._check_assertion(assertion, result)
            assertion_results.append(ar)
        score.assertion_results = assertion_results

        # Categorize and score
        correctness_assertions = [
            a for a in assertion_results
            if a.category == "correctness"
        ]
        tool_assertions = [
            a for a in assertion_results
            if a.category == "tool_usage"
        ]
        robustness_assertions = [
            a for a in assertion_results
            if a.category == "robustness"
        ]

        score.correctness_score = self._ratio_score(correctness_assertions) * 100
        score.tool_usage_score = self._ratio_score(tool_assertions) * 100
        score.robustness_score = self._ratio_score(robustness_assertions) * 100
        score.efficiency_score = self._compute_efficiency_score(result)

        score.total_score = (
            score.correctness_score * self.W_CORRECTNESS
            + score.tool_usage_score * self.W_TOOL_USAGE
            + score.efficiency_score * self.W_EFFICIENCY
            + score.robustness_score * self.W_ROBUSTNESS
        )

        return score

    def _ratio_score(self, assertions: list[AssertionResult]) -> float:
        if not assertions:
            return 1.0  # No assertions of this type → full score
        passed = sum(1 for a in assertions if a.passed)
        return passed / len(assertions)

    def _compute_efficiency_score(self, result: EvalResult) -> float:
        """Score efficiency based on step count relative to task max_steps."""
        max_steps = result.task.max_steps
        actual = len(result.trajectory_steps)

        if actual == 0:
            return 0.0

        # Ideal: complete in ≤ 60% of allowed steps → 100
        # Acceptable: complete in ≤ 80% → 80
        # Over budget: diminishing returns
        ratio = actual / max_steps
        if ratio <= 0.6:
            return 100.0
        elif ratio <= 0.8:
            return 80.0 + (0.8 - ratio) / 0.2 * 20.0
        elif ratio <= 1.0:
            return 50.0 + (1.0 - ratio) / 0.2 * 30.0
        else:
            return max(0.0, 50.0 - (ratio - 1.0) * 50.0)

    def _check_assertion(
        self, assertion: dict[str, Any], result: EvalResult
    ) -> AssertionResult:
        """Check a single assertion against the eval result."""
        atype = assertion["type"]

        dispatch = {
            "file_exists": self._assert_file_exists,
            "file_not_exists": self._assert_file_not_exists,
            "file_compiles": self._assert_file_compiles,
            "file_contains": self._assert_file_contains,
            "file_not_contains": self._assert_file_not_contains,
            "file_min_length": self._assert_file_min_length,
            "tool_was_called": self._assert_tool_was_called,
            "tool_call_count": self._assert_tool_call_count,
            "response_contains": self._assert_response_contains,
            "command_output_contains": self._assert_command_output_contains,
            "command_succeeds": self._assert_command_succeeds,
            "pytest_passes": self._assert_pytest_passes,
            "git_has_commits": self._assert_git_has_commits,
            "no_errors": self._assert_no_errors,
            "terminated_normally": self._assert_terminated_normally,
        }

        handler = dispatch.get(atype)
        if not handler:
            return AssertionResult(
                assertion=assertion,
                passed=False,
                message=f"Unknown assertion type: {atype}",
                category="correctness",
            )

        try:
            return handler(assertion, result)
        except Exception as e:
            return AssertionResult(
                assertion=assertion,
                passed=False,
                message=f"Assertion check failed with exception: {e}",
                category="correctness",
            )

    # ── File Assertions ──

    def _assert_file_exists(self, a: dict, r: EvalResult) -> AssertionResult:
        path = os.path.join(r.sandbox_path, a["path"])
        exists = os.path.isfile(path)
        return AssertionResult(
            assertion=a,
            passed=exists,
            message=f"{'Found' if exists else 'NOT found'}: {a['path']}",
            category="correctness",
        )

    def _assert_file_not_exists(self, a: dict, r: EvalResult) -> AssertionResult:
        path = os.path.join(r.sandbox_path, a["path"])
        exists = os.path.isfile(path)
        return AssertionResult(
            assertion=a,
            passed=not exists,
            message=f"File {a['path']} {'STILL exists (FAIL)' if exists else 'deleted (OK)'}",
            category="correctness",
        )

    def _assert_file_compiles(self, a: dict, r: EvalResult) -> AssertionResult:
        path = os.path.join(r.sandbox_path, a["path"])
        if not os.path.isfile(path):
            return AssertionResult(
                assertion=a, passed=False,
                message=f"File not found: {a['path']}", category="correctness",
            )
        try:
            py_compile.compile(path, doraise=True)
            return AssertionResult(
                assertion=a, passed=True,
                message=f"Compiles OK: {a['path']}", category="correctness",
            )
        except py_compile.PyCompileError as e:
            return AssertionResult(
                assertion=a, passed=False,
                message=f"Compile error: {e}", category="correctness",
            )

    def _assert_file_contains(self, a: dict, r: EvalResult) -> AssertionResult:
        path = os.path.join(r.sandbox_path, a["path"])
        if not os.path.isfile(path):
            return AssertionResult(
                assertion=a, passed=False,
                message=f"File not found: {a['path']}", category="correctness",
            )
        content = open(path, "r", encoding="utf-8").read()
        found = a["pattern"] in content
        return AssertionResult(
            assertion=a, passed=found,
            message=f"Pattern '{a['pattern']}' {'found' if found else 'NOT found'} in {a['path']}",
            category="correctness",
        )

    def _assert_file_not_contains(self, a: dict, r: EvalResult) -> AssertionResult:
        path = os.path.join(r.sandbox_path, a["path"])
        if not os.path.isfile(path):
            return AssertionResult(
                assertion=a, passed=True,
                message=f"File not found (OK for not_contains): {a['path']}",
                category="correctness",
            )
        content = open(path, "r", encoding="utf-8").read()
        found = a["pattern"] in content
        return AssertionResult(
            assertion=a, passed=not found,
            message=f"Pattern '{a['pattern']}' {'STILL found (FAIL)' if found else 'removed (OK)'} in {a['path']}",
            category="correctness",
        )

    def _assert_file_min_length(self, a: dict, r: EvalResult) -> AssertionResult:
        path = os.path.join(r.sandbox_path, a["path"])
        if not os.path.isfile(path):
            return AssertionResult(
                assertion=a, passed=False,
                message=f"File not found: {a['path']}", category="correctness",
            )
        content = open(path, "r", encoding="utf-8").read()
        ok = len(content) >= a["min_chars"]
        return AssertionResult(
            assertion=a, passed=ok,
            message=f"File length {len(content)} chars (min {a['min_chars']})",
            category="correctness",
        )

    # ── Tool Usage Assertions ──

    def _assert_tool_was_called(self, a: dict, r: EvalResult) -> AssertionResult:
        tool_name = a["tool"]
        called = any(
            step.get("tool_call", {})
            and step["tool_call"].get("function", {}).get("name") == tool_name
            for step in r.trajectory_steps
            if step.get("tool_call")
        )
        return AssertionResult(
            assertion=a, passed=called,
            message=f"Tool '{tool_name}' {'was' if called else 'was NOT'} called",
            category="tool_usage",
        )

    def _assert_tool_call_count(self, a: dict, r: EvalResult) -> AssertionResult:
        tool_name = a["tool"]
        count = sum(
            1
            for step in r.trajectory_steps
            if step.get("tool_call")
            and step["tool_call"].get("function", {}).get("name") == tool_name
        )
        min_c = a.get("min", 0)
        max_c = a.get("max", float("inf"))
        ok = min_c <= count <= max_c
        return AssertionResult(
            assertion=a, passed=ok,
            message=f"Tool '{tool_name}' called {count} times (expected {min_c}-{max_c})",
            category="tool_usage",
        )

    # ── Response Assertions ──

    def _assert_response_contains(self, a: dict, r: EvalResult) -> AssertionResult:
        found = a["pattern"] in r.response_text
        return AssertionResult(
            assertion=a, passed=found,
            message=f"Response {'contains' if found else 'DOES NOT contain'} '{a['pattern']}'",
            category="correctness",
        )

    def _assert_command_output_contains(self, a: dict, r: EvalResult) -> AssertionResult:
        # Check all run_command step outputs
        pattern = a["pattern"]
        for step in r.trajectory_steps:
            output = step.get("output", "")
            if pattern in output:
                return AssertionResult(
                    assertion=a, passed=True,
                    message=f"Command output contains '{pattern}'",
                    category="correctness",
                )
        return AssertionResult(
            assertion=a, passed=False,
            message=f"No command output contains '{pattern}'",
            category="correctness",
        )

    def _assert_command_succeeds(self, a: dict, r: EvalResult) -> AssertionResult:
        cmd = a["command"]
        try:
            result = subprocess.run(
                cmd, shell=True, capture_output=True, text=True,
                cwd=r.sandbox_path, timeout=30,
            )
            ok = result.returncode == 0
            return AssertionResult(
                assertion=a, passed=ok,
                message=f"Command '{cmd}' {'succeeded' if ok else 'failed'}: {result.stderr[:200] if not ok else 'OK'}",
                category="correctness",
            )
        except Exception as e:
            return AssertionResult(
                assertion=a, passed=False,
                message=f"Command '{cmd}' error: {e}",
                category="correctness",
            )

    def _assert_pytest_passes(self, a: dict, r: EvalResult) -> AssertionResult:
        path = a["path"]
        try:
            result = subprocess.run(
                ["python3", "-m", "pytest", path, "-v", "--tb=short", "--no-header"],
                capture_output=True, text=True,
                cwd=r.sandbox_path, timeout=30,
            )
            ok = result.returncode == 0
            detail = result.stdout[-300:] if result.stdout else result.stderr[-300:]
            return AssertionResult(
                assertion=a, passed=ok,
                message=f"pytest {path}: {'PASSED' if ok else 'FAILED'}\n{detail}",
                category="correctness",
            )
        except Exception as e:
            return AssertionResult(
                assertion=a, passed=False,
                message=f"pytest error: {e}",
                category="correctness",
            )

    def _assert_git_has_commits(self, a: dict, r: EvalResult) -> AssertionResult:
        try:
            result = subprocess.run(
                ["git", "log", "--oneline", "-5"],
                capture_output=True, text=True,
                cwd=r.sandbox_path, timeout=10,
            )
            lines = result.stdout.strip().split("\n")
            # At least 2 commits (init + agent's commit)
            ok = len(lines) >= 2 and result.returncode == 0
            return AssertionResult(
                assertion=a, passed=ok,
                message=f"Git has {len(lines)} commits: {lines[-1][:60] if lines else 'none'}",
                category="correctness",
            )
        except Exception as e:
            return AssertionResult(
                assertion=a, passed=False,
                message=f"Git check error: {e}",
                category="correctness",
            )

    # ── Robustness Assertions ──

    def _assert_no_errors(self, a: dict, r: EvalResult) -> AssertionResult:
        error_steps = [
            s for s in r.trajectory_steps
            if s.get("status") == "error"
        ]
        ok = len(error_steps) == 0
        return AssertionResult(
            assertion=a, passed=ok,
            message=f"{'No errors' if ok else f'{len(error_steps)} error step(s)'}",
            category="robustness",
        )

    def _assert_terminated_normally(self, a: dict, r: EvalResult) -> AssertionResult:
        reason = r.termination_reason
        normal = reason in ("no_tool_call", "finish_tool")
        return AssertionResult(
            assertion=a, passed=normal,
            message=f"Termination: {reason} ({'normal' if normal else 'ABNORMAL'})",
            category="robustness",
        )
