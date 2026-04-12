# Mimosa

Mimosa is a production-grade AI agent framework powered by the Cortex execution engine. It provides a robust, stateful, and context-aware platform for building powerful agentic applications — from CLI to WebUI, mobile, and desktop.

## 🌟 Key Features

*   **CascadeExecutor Engine**: The heart of the agent loop, handling LLM interactions, tool calls (with parallel execution support), and deterministic state transitions.
*   **Session Management**: A robust `SessionManager` that allows concurrent `CascadeSession` tracking. It implements a strict state machine (`IDLE` → `RUNNING` → `BUSY` → `CANCELING`) safely managed via threading locks, mirroring the `sync.Mutex` and goroutine patterns.
*   **Trajectory Tracking**: The `CortexTrajectory` module maintains a comprehensive audit trail of every agent step, including input, output, timing, and token usage.
*   **Context Window & Token Budgeting**: Built-in mechanisms for prompt section assembly (system + memories + history + user input) combined with dynamic token compaction and truncation to never exceed model limits.
*   **Crash Recovery & Checkpointing**: Trajectories can be saved asynchronously as checkpoints, allowing recovering conversation states natively.
*   **Extensive Tool Registry**: Comes pre-packaged with 51 default tools spanning multiple domains:
    *   File Operations (View, Write, Find, Replace)
    *   Search (Grep, Web Search, AST references)
    *   Terminal & Command Execution
    *   Memory Management (Save, Retrieve, Auto-summarize)
    *   Subagent capabilities
*   **Dynamic Modes**: Supports different operating modes (`ask`, `plan`, `code`), dynamically adjusting system prompts and tool permissions.

## 🏗 Architecture Overview

The framework implements the core components of the Cortex architecture in Python:

1.  **Engine** (`cortex/engine.py`):
    *   Reads user input, builds context-aware prompts.
    *   Calls the LLM and parses tool calls.
    *   Executes native tool calls in isolated thread pools (`ThreadPoolExecutor`).
2.  **Session** (`cortex/session.py`):
    *   Controls independent conversation lifecycles.
    *   Tracks staleness, handles graceful cancellations, and prevents race conditions across multi-turn agent interactions.
3.  **Trajectory** (`cortex/trajectory.py`):
    *   The source of truth for history. Skips internal/system steps during prompt generation to save token bandwidth while keeping a complete execution record.

## 🚀 Quick Start

### Prerequisites
*   Python 3.10+
*   OpenAI API Key (or compatible endpoint setup in environment variables)

### Usage

Run the agent via the CLI entry point (`main.py`):

```bash
# Start the interactive agent in the current workspace
python main.py --workspace ./

# Specify a different model and log level
python main.py --model gpt-4o --log-level INFO
```

### CLI Commands (Interactive Mode)
Once inside the interactive prompt (`🧑 You: `), you can type your requests or use system commands:
*   `quit` / `exit` / `q`: Exit the agent.
*   `stats`: View execution statistics, token usage, and trajectory details.
*   `memories`: View the agent's auto-summarized and explicitly saved memories.
*   `tools`: List all registered tools and their descriptions.

## 📂 Project Structure

```text
.
├── main.py                  # CLI entry point and initialization
├── cortex/
│   ├── engine.py            # CascadeExecutor (Agent inner loop)
│   ├── session.py           # SessionManager (Concurrency & State)
│   ├── trajectory.py        # CortexTrajectory (Audit trail & checkpointing)
│   ├── config.py            # Configuration logic
│   ├── context.py           # Context window and truncation logic
│   ├── system_prompt.py     # System prompt definitions
│   ├── llm/                 # LLM Client and Message schemas
│   ├── memory/              # Memory persistence and management
│   ├── prompt/              # Mode profiles (Ask/Plan/Code)
│   └── tools/               # 51 Tools registry and base classes
├── server.py                # FastAPI backend server (REST + SSE)
├── webui/                   # Mimosa WebUI frontend
├── feishu/                  # Feishu/Lark channel bridge
├── wechat/                  # WeChat iLink channel bridge
├── tests/                   # Automated test suite (1219+)
└── start.sh                 # Production start script
```

## 🖥 Server Mode & Process Management

We provide an industrial-grade process management system suitable for stable, long-running deployments. It features a built-in watchdog (`cortex/daemon.py`), exponential backoff crash restarts, liveness checks, out-of-memory isolation, and graceful shutdown.

You control the server through the unified `start.sh` CLI:

```bash
# 1. Foreground (interactive testing)
./start.sh
# Press Ctrl+C to stop

# 2. Background Daemon (Recommended)
./start.sh daemon
./start.sh status   # Check liveness and health
./start.sh stop     # Graceful shutdown (SIGTERM -> SIGKILL)
./start.sh restart  # Zero-downtime restart

# 3. macOS Native Service (Survives reboots)
./start.sh install
launchctl start com.cortex.agent
```

The server binds to `0.0.0.0` (Port configurable via `.env` or `PORT=8000`) and serves both the REST API and the WebUI at `/`.
Log retention is automatically capped at 10MB x 5 rotation files.

### Messaging Channels

`start.sh` can also launch the bundled Feishu and WeChat channel bridges alongside Cortex.

- Feishu bridge starts automatically when `feishu/.env` exists.
- WeChat bridge starts automatically when `wechat/.env` exists.
- Both bridges connect to the local Cortex SSE API at `CORTEX_API_BASE` and keep per-conversation context through `cascade_id`.

WeChat quick start:

```bash
cp wechat/.env.example wechat/.env
cd wechat
npm install
npm start
```

On first launch, the WeChat bridge will print an official iLink QR code for login. After that, you can start the whole stack with:

```bash
./start.sh
```

## 🔒 Security & Authentication

When deployed to the public internet, all API endpoints are protected by **Bearer Token authentication**.

### How It Works

1. **Auto-generated token**: On first startup, the server generates a cryptographically secure 43-character token and saves it to `.cortex/auth_token` (permissions `0600`).
2. **Global middleware**: Every API request (except health checks and static files) must include the token.
3. **Timing-safe comparison**: Token verification uses `hmac.compare_digest` to prevent timing attacks.

### Token Sources (Priority Order)

| Source | Usage |
|--------|-------|
| `CORTEX_API_KEY` env var | Highest priority. Ideal for Docker/CI. |
| `.cortex/auth_token` file | Auto-generated on first run. |
| Auto-generate | Created if neither above exists. |

### Authenticating Requests

**Option A — HTTP Header** (recommended):
```bash
curl -H "Authorization: Bearer YOUR_TOKEN" http://localhost:8000/v1/models
```

**Option B — Query Parameter** (for SSE/EventSource):
```bash
curl "http://localhost:8000/v1/models?token=YOUR_TOKEN"
```

### Exempt Paths (No Auth Required)

| Path | Purpose |
|------|---------|
| `GET /health` | Health check / monitoring probe |
| `GET /` | Root page (WebUI HTML) |
| `GET /webui/*` | Static assets (JS, CSS, images) |
| `GET /v1/auth/token` | Token retrieval — **loopback only** (127.0.0.1 / ::1); remote → `403` |
| `POST /v1/auth/verify` | Validate a token (returns `{valid: bool}`, never the token itself) |
| `GET /favicon.ico` | Browser icon |

### WebUI Auto-Login

- **Localhost access**: The WebUI automatically fetches the token from `/v1/auth/token` — zero manual input needed.
- **Remote access**: A login overlay appears. Paste the token from `.cortex/auth_token` on the server.
- Token is stored in `localStorage` and reused across sessions.

### Finding Your Token

```bash
# On the server machine:
cat .cortex/auth_token

# Or set a custom key:
export CORTEX_API_KEY=my-custom-api-key
```

### Mobile App / Flutter

Add the token to all HTTP requests:
```dart
headers: {'Authorization': 'Bearer $apiKey'}
```

For SSE connections (EventSource), append as query parameter:
```
/v1/arenas/{id}/events?start_index=0&token=YOUR_TOKEN
```

## 🧪 Testing

Run the full test suite:

```bash
python -m pytest tests/ -v
```

The test suite includes **1219+ automated tests** covering:

| Category | Tests | What's Tested |
|----------|-------|---------------|
| Auth Middleware | 30+ | Token validation, exempt paths, timing safety, edge cases |
| Notification System | 30+ | Parallel dispatch, channel lifecycle, delivery tracking |
| SSRF Protection | 14 | URL filter parametric tests (localhost, metadata IPs, etc.) |
| Webhook Endpoint | 15+ | Auth, payload, Content-Length guard, history |
| Skill Management | 20+ | YAML safety, CRUD API, injection defense |
| Concurrency | 5+ | 50-thread stress tests, race condition detection |
| End-to-End | 5+ | Full integration flows |

## ⚙️ Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `{PROVIDER}_API_KEY` | Yes | API key for the LLM provider (e.g., `SILICON_API_KEY`) |
| `{PROVIDER}_API_BASE` | No | Custom API base URL |
| `{PROVIDER}_MODELS` | No | Comma-separated model list |
| `ACTIVE_PROVIDER` | No | Default provider name |
| `PORT` | No | Server port (default: `8000`) |
| `CORTEX_API_KEY` | No | Override auth token for API access |
| `WEBHOOK_SECRET` | No | If set, webhook triggers require this secret |
| `NOTIFY_WEBHOOK_URL` | No | Default webhook URL for notifications |
