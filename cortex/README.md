# Cortex

Cortex is the core single-agent runtime for Mimosa. It owns the agent loop, tool execution, prompt construction, memory integration, session state, and model-provider abstraction.

## Design boundary

Cortex should stay domain-neutral and UI-agnostic:

- **No product UI code**: WebUI, Flutter, desktop, and messaging bridges call Cortex through the server/CLI layer.
- **No vertical workflow logic**: scheduling, arena/swarm, browser/computer automation, and quant-specific flows do not belong in the core runtime.
- **Stable extension points**: add capabilities through tools, MCP servers, memory providers, prompt sections, or session runners.

## Package map

```text
cortex/
├── engine.py              # CascadeExecutor: agent loop, LLM calls, tool dispatch
├── runner.py              # Streaming runner used by HTTP/SSE surfaces
├── session.py             # Session lifecycle, persistence index, restored state
├── trajectory.py          # Durable step history and message replay
├── config.py              # Runtime configuration and environment loading
├── context.py             # Execution context passed into tools
├── constants.py           # Shared enums/constants for tools, API, SSE
├── llm/                   # OpenAI-compatible client, messages, model utilities
├── tools/                 # Tool base classes, registry, defaults, concrete tools
├── memory/                # Unified memory, extraction, search, compaction
├── prompt/                # Mode profiles and prompt section helpers
├── mcp_manager.py         # External MCP server discovery/registration
├── auth.py                # Local API token helpers
├── db.py                  # SQLite persistence primitives
├── notify.py              # Notification abstractions
├── recovery.py            # Session auto-recovery support
├── terminal.py            # Stateful terminal wrapper
└── skills.py              # Skill discovery/loading helpers
```

## Core flow

```text
Client/CLI request
  -> StreamingAgentRunner or direct CascadeExecutor
  -> CascadeConfig + ToolRegistry + MemoryManager
  -> CortexTrajectory records the user turn
  -> prompt builder assembles system/context/history/tools
  -> LLMClient streams a response
  -> tool calls execute through StepHandler implementations
  -> trajectory/checkpoints/memory are updated
  -> final text or SSE events return to the caller
```

## Extension guide

**Add a built-in tool**

1. Implement `Tool` or `ToolConverter + StepHandler` under `cortex/tools/`.
2. Register it in `cortex/tools/defaults.py` if it belongs in the default bundle.
3. Add focused tests for schema generation, argument validation, and execution.

**Add an external integration**

Prefer MCP or server routes over hard-coding vendor logic in `engine.py`. Keep Cortex generic and push product-specific orchestration to `server.py`, `routes/`, or a client-specific package.

**Add memory behavior**

Use `cortex/memory/runtime.py` as the construction boundary and keep persistence/search concerns inside `cortex/memory/`.

## High-risk files

These are central and should be changed carefully:

- `engine.py`: agent loop and tool-call semantics
- `trajectory.py`: replay/checkpoint format
- `llm/client.py`: provider compatibility and streaming parsing
- `tools/base.py`: tool schema/execution contracts
- `memory/manager.py`: memory persistence/search behavior
