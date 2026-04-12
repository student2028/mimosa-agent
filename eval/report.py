"""
Eval Report — terminal table and Markdown report generator.

Produces:
  1. Rich terminal output with colored scoring table
  2. Markdown report file with full detail breakdown
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import TextIO

from eval.evaluator import EvalScore


# ═══════════════════════════════════════════
# Terminal Output
# ═══════════════════════════════════════════

def _score_color(score: float) -> str:
    """ANSI color for a score."""
    if score >= 90:
        return "\033[92m"  # green
    elif score >= 70:
        return "\033[93m"  # yellow
    elif score >= 50:
        return "\033[33m"  # orange
    else:
        return "\033[91m"  # red


RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"


def print_results_table(
    scores: list[EvalScore],
    model: str,
    total_time: float,
) -> None:
    """Print a formatted results table to the terminal."""
    print()
    print(f"{BOLD}╔══════════════════════════════════════════════════════════════════════╗{RESET}")
    print(f"{BOLD}║  Cortex Agent Eval Benchmark                                       ║{RESET}")
    print(f"{BOLD}║  Model: {model:<58s} ║{RESET}")
    print(f"{BOLD}╠══════╦══════════════════════╦═══════╦═══════╦══════════╦════════════╣{RESET}")
    print(f"{BOLD}║  ID  ║ Task                 ║ Score ║ Steps ║ Tokens   ║ Time       ║{RESET}")
    print(f"{BOLD}╠══════╬══════════════════════╬═══════╬═══════╬══════════╬════════════╣{RESET}")

    total_score = 0.0
    total_steps = 0
    total_tokens = 0
    passed = 0
    failed = 0

    for s in scores:
        color = _score_color(s.total_score)
        status = "✓" if s.passed else "✗"
        score_str = f"{s.total_score:5.1f}"
        if s.error:
            score_str = " ERR "
            color = "\033[91m"
            status = "✗"
            failed += 1
        elif s.passed:
            passed += 1
        else:
            failed += 1

        print(
            f"║ {s.task_id:>4s} ║ {s.task_name:<20s} ║"
            f" {color}{score_str}{RESET} ║"
            f" {s.steps:>5d} ║"
            f" {s.total_tokens:>8,d} ║"
            f" {s.latency_seconds:>7.1f}s {status} ║"
        )

        total_score += s.total_score
        total_steps += s.steps
        total_tokens += s.total_tokens

    avg_score = total_score / len(scores) if scores else 0
    avg_steps = total_steps / len(scores) if scores else 0
    avg_color = _score_color(avg_score)

    print(f"{BOLD}╠══════╬══════════════════════╬═══════╬═══════╬══════════╬════════════╣{RESET}")
    print(
        f"{BOLD}║      ║ {'AVERAGE':>20s} ║"
        f" {avg_color}{avg_score:5.1f}{RESET}{BOLD} ║"
        f" {avg_steps:>5.0f} ║"
        f" {total_tokens:>8,d} ║"
        f" {total_time:>7.1f}s   ║{RESET}"
    )
    print(f"{BOLD}╚══════╩══════════════════════╩═══════╩═══════╩══════════╩════════════╝{RESET}")
    print()
    print(
        f"  {BOLD}Results:{RESET} "
        f"\033[92m{passed} passed{RESET}, "
        f"\033[91m{failed} failed{RESET} "
        f"({len(scores)} total)"
    )
    print()


# ═══════════════════════════════════════════
# Markdown Report
# ═══════════════════════════════════════════

def generate_markdown_report(
    scores: list[EvalScore],
    model: str,
    total_time: float,
    output_path: str | None = None,
) -> str:
    """Generate a Markdown eval report."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    avg_score = sum(s.total_score for s in scores) / len(scores) if scores else 0
    total_tokens = sum(s.total_tokens for s in scores)

    lines = [
        f"# Cortex Agent Eval Report",
        f"",
        f"- **Model**: `{model}`",
        f"- **Date**: {now}",
        f"- **Tasks**: {len(scores)}",
        f"- **Average Score**: {avg_score:.1f} / 100",
        f"- **Total Tokens**: {total_tokens:,}",
        f"- **Total Time**: {total_time:.1f}s",
        f"",
        f"## Summary",
        f"",
        f"| ID | Task | Score | Correct | Tools | Efficiency | Robust | Steps | Tokens | Time |",
        f"|:---|:-----|------:|--------:|------:|-----------:|-------:|------:|-------:|-----:|",
    ]

    for s in scores:
        status = "✅" if s.passed else "❌"
        score = f"{s.total_score:.1f}" if not s.error else "ERR"
        lines.append(
            f"| {s.task_id} | {s.task_name} {status} | {score} | "
            f"{s.correctness_score:.0f} | {s.tool_usage_score:.0f} | "
            f"{s.efficiency_score:.0f} | {s.robustness_score:.0f} | "
            f"{s.steps} | {s.total_tokens:,} | {s.latency_seconds:.1f}s |"
        )

    lines.extend([
        f"",
        f"## Detailed Assertion Results",
        f"",
    ])

    for s in scores:
        icon = "✅" if s.passed else "❌"
        lines.append(f"### {s.task_id} — {s.task_name} {icon} ({s.total_score:.1f})")
        lines.append(f"")
        if s.error:
            lines.append(f"> **Error**: {s.error}")
            lines.append(f"")
            continue

        for ar in s.assertion_results:
            check = "✅" if ar.passed else "❌"
            a_type = ar.assertion.get("type", "?")
            lines.append(f"- {check} `{a_type}`: {ar.message}")
        lines.append(f"")

    # Tier breakdown
    lines.extend([
        f"## Tier Breakdown",
        f"",
        f"| Tier | Description | Avg Score | Pass Rate |",
        f"|:-----|:------------|----------:|----------:|",
    ])

    tier_names = {
        1: "Basic Tool Calling",
        2: "Single File Editing",
        3: "Multi-Step Reasoning",
        4: "Complex Tasks",
        5: "Extreme Challenges",
        6: "System & Ops (系统运维)",
        7: "Real-World Practical (日常实用)",
        8: "Advanced Functional (高级功能)",
        9: "Programming Ability (编程能力)",
    }
    for tier in sorted(set(s.tier for s in scores)):
        tier_scores = [s for s in scores if s.tier == tier]
        avg = sum(s.total_score for s in tier_scores) / len(tier_scores)
        pass_rate = sum(1 for s in tier_scores if s.passed) / len(tier_scores) * 100
        lines.append(
            f"| {tier} | {tier_names.get(tier, '?')} | {avg:.1f} | {pass_rate:.0f}% |"
        )

    lines.append(f"")
    lines.append(f"---")
    lines.append(f"*Generated by Cortex Agent Eval Benchmark*")

    report = "\n".join(lines)

    if output_path:
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(report)

    return report
