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
└── docs/          # architecture, persistence, rules, guides
```

## Cortex package layout

```text
cortex/
├── config/        # settings, constants, env, logging
├── core/          # CascadeExecutor (agent loop)
│   ├── engine.py           # thin orchestration (~370 lines)
│   ├── turn_lifecycle.py   # turn setup, finalize, post-turn memory
│   ├── run_loop.py         # shared sync/async loop
│   ├── checkpoint.py
│   ├── prompt_builder.py
│   ├── llm_invoke.py
│   ├── tool_runner.py
│   ├── registration.py
│   └── errors.py
├── streaming/     # SSE StreamingAgentRunner + RunnerDeps
├── state/         # session, trajectory, db (single .cortex/cortex.db)
├── llm/           # client, parsers, messages, context window
├── memory/        # manager, entry, tool_compaction, retrieval
├── tools/         # tool registry and handlers
├── prompt/        # system prompt, modes, workspace context
├── extensions/    # MCP, skills, hooks, providers, agent profiles
├── integrations/  # auth middleware, notification channels
├── utils/         # recovery, terminal state
└── daemon.py      # process supervisor (cortexd)
```

See also [persistence.md](./persistence.md) for SQLite layout and bootstrap rules.

## Routes layout

`server.py` bootstraps `host.app_state.MimosaState`, attaches it to `app.state.mimosa`, and registers routers. Handlers use `routes.deps.mimosa(request)` or `host.app_state.get_mimosa_state()` — not lazy `import server` inside handlers.

```text
host/
├── app_state.py    # MimosaState, paths, providers, init_session_manager
└── request_url.py  # public base URL inference

routes/
├── deps.py         # FastAPI Depends helper
├── chat.py         # streaming chat (SSE)
├── chats.py        # /v1/chats CRUD (uses mimosa(request).cortex_db)
├── health.py       # GET /health
├── files.py        # /v1/fs, proxy-image, browse-dir, create-dir
├── models_api.py   # /v1/models, providers/reload, /v1/tools
├── global_config.py # /v1/env, /v1/config, /v1/rules
└── …               # auth, skills, mcp, tts, cascade, etc.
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

## Agent turn lifecycle

Production path: `StreamingAgentRunner` → `CascadeExecutor.execute_async()` → `run_loop_async()`.

Turn boundaries live in `cortex/core/turn_lifecycle.py`:

1. **`begin_turn`** — reset counters, create user step, optional checkpoint
2. **`run_loop_async`** — LLM + tool loop (shared with sync path)
3. **`finalize_turn`** — log stats, persist checkpoint
4. **`schedule_async_post_turn_cleanup`** — memory summarize, observations, prune (non-blocking)

Sync callers (`eval/`, subagents, tests) use `execute()` with blocking cleanup.

## Persistence bootstrap

Application startup (`bootstrap_mimosa_state`):

1. `get_db(.cortex/cortex.db)` — single SQLite file for sessions, chats, notifications
2. `init_session_manager(db, checkpoint_dir)` — once; `get_session_manager()` thereafter
3. `MimosaState.cortex_db` — same instance used by chat routes and notifications

Trajectory JSON checkpoints: `.cortex/checkpoints/checkpoint_{id}.json` only.

## Cortex responsibilities

- **Execution**: `CascadeExecutor` owns turn orchestration; loop logic in `run_loop.py`.
- **Streaming**: `StreamingAgentRunner` bridges the engine to SSE clients.
- **Conversation state**: `CortexTrajectory` records replayable user/model/tool steps.
- **Sessions**: `SessionManager` tracks concurrent/restored agent sessions.
- **Tools**: `ToolRegistry` exposes schemas and dispatches calls to handlers.
- **Model access**: `LLMClient` normalizes OpenAI-compatible providers.
- **Memory**: `MemoryManager` handles retrieval, dedup, and consolidation.
- **Prompting**: prompt modules provide modes, sections, and system prompt assembly.

## Stability rules

- Keep `cortex/core/engine.py` focused on orchestration, not concrete tool lists or product routes.
- Keep default tool composition in `cortex/tools/defaults.py`.
- Keep client-specific behavior outside `cortex/` unless it is a generic extension point.
- Initialize `SessionManager` only via `init_session_manager` during bootstrap.
- Route handlers must not fall back to ad-hoc `get_db()` when MimosaState is available.
- Add tests at the boundary being changed: tool schema/execution, route behavior, or engine loop semantics.

## Recommended next refactors

1. Further trim `cortex/memory/manager.py` prompt injection / import paths if it grows again.
2. Deduplicate sync/async streaming handlers in `cortex/llm/client.py` if they diverge.
3. Add optional deprecated import shims (`cortex.engine` → `cortex.core.engine`) if external callers still exist.
