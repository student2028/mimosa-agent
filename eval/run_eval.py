#!/usr/bin/env python3
"""
Cortex Agent Eval Benchmark — CLI entry point.

Usage:
    # Run all tasks with default model from .env
    python -m eval.run_eval

    # Specify model
    python -m eval.run_eval --model deepseek-ai/DeepSeek-V3.2

    # Run specific tiers
    python -m eval.run_eval --tier 1 2

    # Run specific tasks
    python -m eval.run_eval --tasks file_read fix_syntax

    # Compare multiple models
    python -m eval.run_eval --model deepseek-ai/DeepSeek-V3.2 Pro/moonshotai/Kimi-K2.5

    # Output Markdown report
    python -m eval.run_eval --output eval_report.md
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

# Ensure project root is in path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from eval.evaluator import Evaluator, EvalScore
from eval.report import generate_markdown_report, print_results_table
from eval.runner import EvalRunner
from eval.tasks.catalog import get_tasks_by_names, get_tasks_by_tier


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stderr)],
    )
    # Quiet down noisy libraries
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def run_eval_suite(
    models: list[str],
    tiers: list[int] | None = None,
    task_names: list[str] | None = None,
    output_path: str | None = None,
    cleanup: bool = True,
) -> dict[str, list[EvalScore]]:
    """Run the eval suite for one or more models."""
    # Select tasks
    if task_names:
        tasks = get_tasks_by_names(task_names)
    else:
        tasks = get_tasks_by_tier(tiers)

    if not tasks:
        print("❌ No tasks selected. Check --tier or --tasks arguments.")
        sys.exit(1)

    print(f"\n🧪 Cortex Agent Eval Benchmark")
    print(f"   Tasks: {len(tasks)}")
    print(f"   Models: {', '.join(models)}")
    tier_set = sorted(set(t.tier for t in tasks))
    print(f"   Tiers: {tier_set}")
    print()

    evaluator = Evaluator()
    all_results: dict[str, list[EvalScore]] = {}

    for model in models:
        print(f"{'═' * 70}")
        print(f"  Model: {model}")
        print(f"{'═' * 70}")

        runner = EvalRunner(model=model, project_root=PROJECT_ROOT)
        scores: list[EvalScore] = []
        model_start = time.time()

        for task in tasks:
            print(f"\n  ▶ [{task.id}] {task.name} (tier {task.tier})")

            # Run
            result = runner.run_task(task)

            # Evaluate
            score = evaluator.evaluate(result)
            scores.append(score)

            # Print inline result
            status = "✅" if score.passed else "❌"
            print(
                f"    {status} Score: {score.total_score:.1f} | "
                f"Steps: {score.steps} | "
                f"Tokens: {score.total_tokens:,} | "
                f"Time: {score.latency_seconds:.1f}s"
            )
            if score.error:
                print(f"    ⚠️  Error: {score.error[:100]}")

            # Print failed assertions
            for ar in score.assertion_results:
                if not ar.passed:
                    print(f"    ❌ {ar.assertion.get('type', '?')}: {ar.message[:80]}")

            # Cleanup
            if cleanup:
                runner.cleanup_sandbox(result.sandbox_path)

        model_time = time.time() - model_start

        # Print summary table
        print_results_table(scores, model, model_time)

        # Generate report
        if output_path:
            if len(models) > 1:
                base, ext = os.path.splitext(output_path)
                model_safe = model.replace("/", "_").replace(".", "-")
                report_path = f"{base}_{model_safe}{ext}"
            else:
                report_path = output_path

            generate_markdown_report(scores, model, model_time, report_path)
            print(f"  📄 Report saved to: {report_path}")

        all_results[model] = scores

    # Multi-model comparison
    if len(models) > 1:
        _print_model_comparison(all_results)

    return all_results


def _print_model_comparison(all_results: dict[str, list[EvalScore]]) -> None:
    """Print a comparison table for multiple models."""
    print(f"\n{'═' * 70}")
    print(f"  MODEL COMPARISON")
    print(f"{'═' * 70}")

    print(f"\n  {'Model':<40s} {'Avg Score':>10s} {'Pass Rate':>10s} {'Tokens':>10s}")
    print(f"  {'─' * 40} {'─' * 10} {'─' * 10} {'─' * 10}")

    for model, scores in all_results.items():
        avg = sum(s.total_score for s in scores) / len(scores) if scores else 0
        passed = sum(1 for s in scores if s.passed)
        rate = f"{passed}/{len(scores)}"
        tokens = sum(s.total_tokens for s in scores)
        print(f"  {model:<40s} {avg:>9.1f}  {rate:>10s} {tokens:>10,d}")

    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Cortex Agent Eval Benchmark",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--model", "-m",
        nargs="+",
        default=None,
        help="Model(s) to evaluate. Default: from .env SILICON_DEFAULT_MODEL",
    )
    parser.add_argument(
        "--tier", "-t",
        nargs="+",
        type=int,
        default=None,
        help="Tier(s) to run (1-5). Default: all",
    )
    parser.add_argument(
        "--tasks",
        nargs="+",
        default=None,
        help="Specific task names or IDs to run",
    )
    parser.add_argument(
        "--output", "-o",
        default=None,
        help="Output Markdown report path",
    )
    parser.add_argument(
        "--no-cleanup",
        action="store_true",
        help="Don't clean up sandbox directories (for debugging)",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Verbose logging",
    )

    args = parser.parse_args()
    setup_logging(args.verbose)

    # Determine models
    if args.model:
        models = args.model
    else:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(PROJECT_ROOT, ".env"), override=True)
        default_model = os.environ.get(
            "SILICON_DEFAULT_MODEL", "deepseek-ai/DeepSeek-V3.2"
        )
        models = [default_model]

    run_eval_suite(
        models=models,
        tiers=args.tier,
        task_names=args.tasks,
        output_path=args.output,
        cleanup=not args.no_cleanup,
    )


if __name__ == "__main__":
    main()
