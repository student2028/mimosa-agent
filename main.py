#!/usr/bin/env python3
"""
Mimosa — CLI entry point.
Production-grade AI Agent Framework.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

from cortex import __version__ as _MIMOSA_VERSION
from cortex.config import CascadeConfig
from cortex.core.engine import CascadeExecutor, register_default_tools
from cortex.memory.runtime import build_memory_manager
from cortex.tools.registry import ToolRegistry
from cortex.state.trajectory import CortexTrajectoryStep


def setup_logging(level: str = "INFO", log_file: str | None = None) -> None:
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if log_file:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        handlers.append(logging.FileHandler(log_file))
    logging.basicConfig(level=getattr(logging, level.upper()), format=fmt, handlers=handlers)


def on_step_start(step: CortexTrajectoryStep) -> None:
    tool_name = step.tool_call.function.name if step.tool_call else step.step_type.value
    print(f"\n{'─'*60}\n🔧 [{step.step_number}] {tool_name}")
    for key, value in step.arguments.items():
        d = str(value)[:100]
        print(f"    {key}: {d}{'...' if len(str(value))>100 else ''}")


def on_step_complete(step: CortexTrajectoryStep) -> None:
    icon = "✅" if step.status.value == "done" else "❌"
    dur = f"{step.duration_ms:.0f}ms" if step.duration_ms else ""
    out = (step.output[:500] + "\n...[truncated]") if len(step.output) > 500 else step.output
    print(f"  {icon} {dur}\n  {out}")


def create_agent(args) -> CascadeExecutor:
    config = CascadeConfig.from_env()
    if args.model: config.model = args.model
    config.workspace_paths = [os.path.abspath(args.workspace)] if args.workspace else [os.getcwd()]
    config.memory_file = args.memory_file or os.path.expanduser("~/.cortex/memories.json")
    config.checkpoint_dir = args.checkpoint_dir or os.path.expanduser("~/.cortex/checkpoints")
    config.log_level = args.log_level
    config.max_invocations = args.max_invocations
    setup_logging(config.log_level)

    registry = ToolRegistry()
    register_default_tools(registry)
    memory_manager = build_memory_manager(config)

    return CascadeExecutor(
        config=config, tool_registry=registry, memory_manager=memory_manager,
        on_step_start=on_step_start, on_step_complete=on_step_complete,
    )


def run_interactive(executor: CascadeExecutor) -> None:
    print("╔══════════════════════════════════════════════════╗")
    print(
        "║"
        + " " * 14
        + "Mimosa v"
        + _MIMOSA_VERSION
        + " " * (28 - len(_MIMOSA_VERSION))
        + "║"
    )
    print("║     Production-grade AI Agent Framework         ║")
    print("╠══════════════════════════════════════════════════╣")
    print(f"║  Model:     {executor.config.model:<36s} ║")
    print(f"║  Tools:     {len(executor.tool_registry)} registered{' '*25}║")
    ws = executor.config.workspace_paths[0][:36] if executor.config.workspace_paths else "N/A"
    print(f"║  Workspace: {ws:<36s} ║")
    print("╚══════════════════════════════════════════════════╝")
    print("\nType request. 'quit' to exit, 'stats'/'memories'/'tools' for info.\n")

    while True:
        try:
            user_input = input("🧑 You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break
        if not user_input: continue
        if user_input.lower() in ("quit", "exit", "q"):
            print("Goodbye!"); break
        if user_input.lower() == "stats":
            print(f"\n📊 {executor.get_execution_stats()}\n"); continue
        if user_input.lower() == "memories":
            if executor.memory_manager:
                mems = executor.memory_manager.get_all_memories()
                print(f"\n📝 {len(mems)} memories:")
                for m in mems: print(f"  [{m.source.value}:{m.trigger.value}] {m.content[:80]}")
            print(); continue
        if user_input.lower() == "tools":
            print(f"\n🔧 {len(executor.tool_registry)} tools:")
            for n in sorted(executor.tool_registry.list_tool_names()):
                c = executor.tool_registry.get_converter(n)
                print(f"  • {n}: {c.tool_description()[:60] if c else ''}")
            print(); continue

        print(f"\n🤖 Agent thinking...")
        start = time.time()
        result = executor.execute(user_input)
        elapsed = time.time() - start
        print(f"\n{'═'*60}\n🤖 Agent ({elapsed:.1f}s): {result}\n{'═'*60}\n")


def main() -> None:
    p = argparse.ArgumentParser(description="Mimosa — AI Agent Framework")
    p.add_argument("--model", "-m", default=None)
    p.add_argument("--workspace", "-w", default=None)
    p.add_argument("--memory-file", default=None)
    p.add_argument("--checkpoint-dir", default=None)
    p.add_argument("--max-invocations", type=int, default=50)
    p.add_argument("--log-level", default="WARNING")
    p.add_argument("--input", "-i", default=None, help="Single-shot input")
    args = p.parse_args()

    executor = create_agent(args)
    if args.input:
        print(executor.execute(args.input))
    else:
        run_interactive(executor)

if __name__ == "__main__":
    main()
