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

## Cortex package layout

```text
cortex/
├── config/        # settings, constants, env, logging
├── core/          # CascadeExecutor (agent loop)
│   ├── engine.py
│   ├── run_loop.py
│   ├── checkpoint.py
│   ├── prompt_builder.py
│   ├── token_budget.py
│   ├── llm_invoke.py
│   ├── tool_runner.py
│   ├── registration.py
│   └── errors.py
├── streaming/     # SSE StreamingAgentRunner
├── state/         # session, trajectory, db
├── llm/           # client, messages, context window management
├── memory/        # retrieval, compaction, vector store
├── tools/         # tool registry and handlers
├── prompt/        # system prompt, modes, workspace context
├── extensions/    # MCP, skills, hooks, providers, agent profiles
├── integrations/  # auth middleware, notification channels
├── utils/         # recovery, terminal state
└── daemon.py      # process supervisor (cortexd)
```

## Routes layout

`server.py` wires middleware, lifespan, static assets, and `include_router` calls. Handlers live in focused modules:

```text
routes/
├── chat.py           # streaming chat (SSE)
├── health.py         # GET /health
├── files.py          # /v1/fs, proxy-image, browse-dir, create-dir
├── models_api.py     # /v1/models, providers/reload, /v1/tools
├── global_config.py  # /v1/env, /v1/config, /v1/rules
├── prompt_cards.py   # /api/prompt-cards CRUD
├── feishu.py         # Feishu chat list + notify
├── app.py            # /v1/app/config
└── …                 # auth, chats, skills, mcp, tts, cascade, etc.
```

## Runtime layers

```text
Clients
  WebUI / Flutter / Desktop / WeChat / CLI

API and process layer
  server.py, routes/*, main.py, start.sh, cortex/daemon.py

Agent runtime
  cortex.core.engine, cortex.streaming.runner, cortex.state.*

Capabilities
  cortex.tools, cortex.extensions.mcp_manager, cortex.memory, cortex.prompt

Infrastructure
  cortex.llm, cortex.state.db, cortex.integrations.auth, cortex.config
```

## Cortex responsibilities

Cortex is intentionally small in concept even when individual modules are still large:

- **Execution**: `CascadeExecutor` owns the turn loop and tool-call lifecycle.
- **Streaming**: `StreamingAgentRunner` bridges the engine to SSE clients.
- **Conversation state**: `CortexTrajectory` records replayable user/model/tool steps.
- **Sessions**: `SessionManager` tracks concurrent/restored agent sessions.
- **Tools**: `ToolRegistry` exposes schemas and dispatches calls to handlers.
- **Model access**: `LLMClient` normalizes OpenAI-compatible providers.
- **Memory**: `MemoryManager` and related modules handle retrieval and consolidation.
- **Prompting**: prompt modules provide modes, sections, and system prompt assembly.

## Stability rules

- Keep `cortex/core/engine.py` focused on the agent loop, not concrete tool lists or product routes.
- Keep default tool composition in `cortex/tools/defaults.py`.
- Keep client-specific behavior outside `cortex/` unless it is a generic extension point.
- Prefer explicit stubs for removed subsystems so old clients degrade predictably.
- Add tests at the boundary being changed: tool schema/execution, route behavior, or engine loop semantics.

## Recommended next refactors

1. Split `cortex/memory/manager.py` into storage, retrieval, and extraction services.
2. Further slim `server.py` (agent profile helpers, runner deps factory).
3. Consider extracting shared route utilities (path validation, JSON file helpers).
