# Mimosa Architecture

Mimosa is organized as a product shell around a reusable single-agent runtime.

## Top-level layout

```text
.
├── cortex/        # Reusable agent runtime and extension points
├── server.py      # FastAPI entry (wires host state + routes)
├── host/          # MimosaState bootstrap, request URL helpers
├── routes/        # FastAPI route modules (use host.app_state / routes.deps)
├── webui/         # Browser UI served by the backend
├── app/           # Flutter client
├── desktop/       # Tauri desktop shell
├── wechat/        # WeChat bridge client
├── channels/      # TypeScript channel client utilities
├── eval/          # Evaluation harness
├── tests/         # Python test suite
├── scripts/       # start.sh, deploy, launchd plist, utilities
└── docs/          # architecture, rules, guides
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
│   ├── llm_invoke.py
│   ├── tool_runner.py
│   ├── registration.py
│   └── errors.py
├── streaming/     # SSE StreamingAgentRunner + RunnerDeps
├── state/         # session, trajectory, db
├── llm/           # client, messages, context window
├── memory/        # manager, entry, tool_compaction, retrieval, vector store
├── tools/         # tool registry and handlers
├── prompt/        # system prompt, modes, workspace context
├── extensions/    # MCP, skills, hooks, providers, agent profiles
├── integrations/  # auth middleware, notification channels
├── utils/         # recovery, terminal state
└── daemon.py      # process supervisor (cortexd)
```

## Routes layout

`server.py` bootstraps `host.app_state.MimosaState`, attaches it to `app.state.mimosa`, and registers routers. Handlers use `routes.deps.mimosa(request)` or `host.app_state.get_mimosa_state()` — not lazy `import server` inside handlers.

```text
host/
├── app_state.py    # MimosaState, paths, providers, profiles, RunnerDeps factory
└── request_url.py  # public base URL inference

routes/
├── deps.py         # FastAPI Depends helper
├── chat.py         # streaming chat (SSE)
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
  WebUI / Flutter / Desktop / WeChat

API and process layer
  server.py, routes/*, scripts/start.sh, cortex/daemon.py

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

1. Split `cortex/memory/manager.py` storage/retrieval/extraction (entry + tool_compaction done).
2. Extract `cortex/core/turn_lifecycle.py` from `engine.execute` cleanup blocks.
3. Add optional deprecated import shims (`cortex.engine` → `cortex.core.engine`).
