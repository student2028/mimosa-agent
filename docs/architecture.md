# Mimosa Architecture

Mimosa is organized as a product shell around a reusable single-agent runtime.

## Top-level layout

```text
.
├── cortex/        # Reusable agent runtime and extension points
├── routes/        # FastAPI route modules around Cortex services
├── webui/         # Browser UI served by the backend
├── app/           # Flutter client
├── desktop/       # Tauri desktop shell
├── wechat/        # WeChat bridge client
├── channels/      # TypeScript channel client utilities
├── eval/          # Evaluation harness
├── tests/         # Python test suite
├── main.py        # CLI entry point
├── server.py      # FastAPI application entry point
└── start.sh       # Local runtime launcher
```

## Runtime layers

```text
Clients
  WebUI / Flutter / Desktop / WeChat / CLI

API and process layer
  server.py, routes/*, main.py, start.sh

Agent runtime
  cortex.runner, cortex.engine, cortex.session, cortex.trajectory

Capabilities
  cortex.tools, cortex.mcp_manager, cortex.memory, cortex.prompt

Infrastructure
  cortex.llm, cortex.db, cortex.auth, cortex.log_config, cortex.terminal
```

## Cortex responsibilities

Cortex is intentionally small in concept even when individual modules are still large:

- **Execution**: `CascadeExecutor` owns the turn loop and tool-call lifecycle.
- **Conversation state**: `CortexTrajectory` records replayable user/model/tool steps.
- **Sessions**: `SessionManager` tracks concurrent/restored agent sessions.
- **Tools**: `ToolRegistry` exposes schemas and dispatches calls to handlers.
- **Model access**: `LLMClient` normalizes OpenAI-compatible providers.
- **Memory**: `MemoryManager` and related modules handle retrieval and consolidation.
- **Prompting**: prompt modules provide modes, sections, and system prompt assembly.

## Stability rules

- Keep `cortex/engine.py` focused on the agent loop, not concrete tool lists or product routes.
- Keep default tool composition in `cortex/tools/defaults.py`.
- Keep client-specific behavior outside `cortex/` unless it is a generic extension point.
- Prefer explicit stubs for removed subsystems so old clients degrade predictably.
- Add tests at the boundary being changed: tool schema/execution, route behavior, or engine loop semantics.

## Recommended next refactors

1. Split `server.py` by moving remaining route handlers into `routes/` modules.
2. Split `cortex/engine.py` into prompt building, LLM invocation, and tool execution helpers.
3. Split `cortex/memory/manager.py` into storage, retrieval, and extraction services.
4. Decide whether WebUI schedule/arena panels should remain as disabled UI or be removed.
