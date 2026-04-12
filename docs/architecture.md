# Mimosa Architecture

## System Overview

Mimosa is a production-grade AI agent framework built with Python (FastAPI backend) and vanilla JS (WebUI frontend). It supports multi-model, multi-provider LLM orchestration with a rich tool ecosystem.

```mermaid
graph TB
    subgraph Frontend
        WebUI["WebUI (app.js)"]
        Mobile["Mobile App (Flutter)"]
        Desktop["Desktop (Tauri)"]
    end

    subgraph Backend["FastAPI Server (server.py)"]
        Auth["Auth Middleware"]
        Routes["Route Modules (routes/)"]
        SSE["SSE Streaming"]
    end

    subgraph Core["Cortex Engine"]
        Engine["CascadeExecutor"]
        Context["Context Manager"]
        Trajectory["Trajectory Tracker"]
        SystemPrompt["System Prompt Builder"]
    end

    subgraph LLM["LLM Layer"]
        Client["LLM Client"]
        Providers["Multi-Provider"]
        Sanitize["Response Sanitizer"]
    end

    subgraph Tools["Tool System"]
        Registry["Tool Registry"]
        FileTools["File Tools"]
        CommandTools["Command Tools"]
        AdvancedTools["Advanced Tools"]
        AgentTools["Agent/Subagent Tools"]
        MCP["MCP Manager"]
    end

    subgraph Memory["Memory System"]
        MemManager["Memory Manager"]
        VectorStore["Vector Store (SQLite)"]
        HybridSearch["Hybrid Search (FTS5)"]
        Embeddings["Embedding Provider"]
    end

    subgraph Arena["Multi-Agent Arena"]
        ArenaCore["Arena Core"]
        Orchestrator["Orchestrator"]
        ArenaManager["Arena Manager"]
    end

    subgraph Scheduler["Task Scheduler"]
        Timer["Timer Loop"]
        Schedule["Schedule Engine"]
        Store["Scheduler Store"]
        Ops["Operations"]
    end

    WebUI --> Auth
    Mobile --> Auth
    Desktop --> Auth
    Auth --> Routes
    Routes --> Engine
    Engine --> Client
    Client --> Providers
    Engine --> Registry
    Registry --> FileTools
    Registry --> CommandTools
    Registry --> AdvancedTools
    Registry --> AgentTools
    Registry --> MCP
    Engine --> Context
    Engine --> Trajectory
    Engine --> MemManager
    MemManager --> VectorStore
    MemManager --> HybridSearch
    VectorStore --> Embeddings
    Engine --> ArenaCore
    ArenaCore --> Orchestrator
    Timer --> Ops
    Ops --> Engine
```

## Package Structure

```
cortex/                     # Core engine package
├── engine.py               # CascadeExecutor — main agent loop
├── config.py               # CascadeConfig, enums, hook definitions
├── context.py              # Token-aware context compaction & truncation
├── session.py              # Session lifecycle management
├── trajectory.py           # Step tracking & trajectory serialization
├── system_prompt.py        # Dynamic system prompt construction
├── providers.py            # Multi-provider discovery & model resolution
├── auth.py                 # Token auth + BearerTokenMiddleware
├── registry.py             # Agent profile registry
├── skills.py               # Skill discovery (YAML frontmatter)
├── notify.py               # Multi-channel notification system
├── mcp_manager.py          # Model Context Protocol server management
├── daemon.py               # Process manager (launchd integration)
├── db.py                   # Unified SQLite persistence
├── logging.py              # Structured logging (JSON/pretty)
├── terminal.py             # PTY terminal management
│
├── llm/                    # LLM abstraction layer
│   ├── client.py           # Multi-provider completion client
│   ├── message.py          # ChatMessage, Role, ToolCall models
│   └── sanitize.py         # Response sanitization & repair
│
├── memory/                 # Memory system
│   ├── manager.py          # MemoryManager (core + archival)
│   ├── vectorstore.py      # SQLite-backed vector store
│   ├── hybrid_search.py    # FTS5 + vector hybrid search
│   ├── embeddings.py       # Embedding provider abstraction
│   ├── runtime.py          # Runtime memory initialization
│   └── schema.py           # Schema migrations
│
├── arena/                  # Multi-agent collaboration
│   ├── arena_core.py       # Arena class (messages, events, work items)
│   ├── orchestrator.py     # Handoff/RoundRobin/Manual orchestration
│   ├── manager.py          # ArenaManager (CRUD, persistence)
│   ├── models.py           # Data models (participants, messages, events)
│   ├── memory.py           # LayeredMemoryStore
│   ├── enums.py            # Arena-specific enums
│   └── __init__.py         # Public API re-exports
│
├── scheduler/              # Autonomous task scheduling
│   ├── scheduler.py        # Scheduler lifecycle
│   ├── timer.py            # Timer loop, watchdog, dispatch
│   ├── schedule.py         # Cron/interval/at schedule computation
│   ├── state.py            # UserSchedule, SchedulerConfig models
│   ├── store.py            # SchedulerStore (SQLite persistence)
│   └── ops.py              # Manual trigger operations
│
├── tools/                  # Tool implementations
│   ├── base.py             # Tool ABC, StepType, StepStatus, StepResult
│   ├── registry.py         # ToolRegistry (discovery, filtering)
│   ├── file_tools.py       # view_file, write_file, list_dir
│   ├── command_tools.py    # run_command, command_status, send_command_input
│   ├── advanced_tools.py   # web search, URL fetch, git, compile
│   ├── extra_tools.py      # code analysis, refactoring tools
│   ├── agent_tools.py      # finish, inform, ask_user, suggestions
│   ├── subagent.py         # Sub-agent spawning & management
│   └── work_item_tools.py  # Arena DAG task management
│
├── acp/                    # Agent Communication Protocol
│   ├── agent.py            # ACP agent bridge
│   ├── client.py           # HTTP client for Cortex API
│   ├── transport.py        # Stdio NDJSON transport
│   └── main.py             # CLI entry point
│
└── prompt/                 # Prompt engineering
    └── modes.py            # Mode-specific prompt templates

routes/                     # FastAPI route modules
├── auth.py, memories.py, skills.py, notify.py
├── agent_profiles.py, webhook.py, mcp.py, tts.py
├── cascade.py, schedules.py, arenas.py, debug.py

server.py                   # FastAPI app entry point
tests/                      # 975+ automated tests (32 test files)
webui/                      # Frontend (HTML/JS/CSS)
```

## Key Design Decisions

### Async-First Engine
The `CascadeExecutor` provides both sync and async execution paths. The async path is the primary implementation; the sync path is a convenience wrapper.

### Token-Aware Context Management
Context compaction uses a 3-phase approach:
1. **Trim**: Individual oversized tool outputs are truncated
2. **Compact**: LLM summarizes old context into a digest (preferred)
3. **Truncate**: Drop oldest messages as fallback

### Multi-Provider Architecture
Providers are auto-discovered from environment variables (`{PROVIDER}_API_KEY`, `{PROVIDER}_MODELS`, etc.) and resolved at runtime via `resolve_model_selection()`.

### SQLite-First Persistence
All persistence (sessions, memories, schedules, vector store) uses SQLite via APSW, avoiding external database dependencies.

### Exception Policy
"Narrow-by-default": 138 broad `except Exception` catches were narrowed to specific types. 58 remain, justified for agent loop crash guards, API boundary leak prevention, and third-party compatibility.
