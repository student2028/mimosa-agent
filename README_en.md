# Mimosa

[简体中文](README.md) | [English](README_en.md)


Mimosa is a self-hostable agent stack built around the Cortex execution engine. The repository includes the Python backend, WebUI, Flutter app, desktop shell, and messaging bridges in one codebase.

## What You Can Run

- `server.py` + `webui/`: FastAPI backend and browser UI
- `app/`: Flutter client for mobile and desktop
- `desktop/`: Tauri shell that loads the local WebUI

## Quick Start

This is the fastest way to get a usable local setup.

### 1. Install prerequisites

- Python 3.10+
- [`uv`](https://docs.astral.sh/uv/) for Python dependency management
- An LLM provider API key supported by `.env.example`

### 2. Create your local environment file

```bash
cp .env.example .env
```

Edit `.env` and set at least:

- `ACTIVE_PROVIDER`
- the matching `{PROVIDER}_API_KEY`
- optionally `{PROVIDER}_API_BASE` if you use a compatible endpoint

### 3. Start the backend and WebUI

```bash
./start.sh
```

This command will:

- install Python dependencies with `uv`
- load `.env`
- start the FastAPI server on `http://127.0.0.1:8000`
- serve the WebUI at `/`

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser.

### 4. Understand authentication

On first startup, Mimosa creates `.cortex/auth_token` unless you provide `CORTEX_API_KEY`.

- Local browser access to `127.0.0.1` or `localhost` can fetch the token automatically
- Remote clients must send `Authorization: Bearer <token>`
- You can inspect the current token with:

```bash
cat .cortex/auth_token
```


## Design Philosophy

Mimosa is designed to be a **pure, lightweight, and highly cohesive** single-agent framework.
In our recent architectural cleanup, we intentionally removed complex vertical features to keep the core engine minimalist and robust:
- ❌ **Removed Multi-Agent Collaboration (Swarm/Arena)**: Focused on deep reasoning and tool use for a single agent, avoiding the complexity of multi-model state machines.
- ✅ **Built-in Scheduler (Cron)**: Background `scheduler_loop` in `server.py` plus `schedule_cron` / `manage_schedule` tools and `/v1/schedules` REST for the WebUI.
- ❌ **Removed Desktop Automation (Computer Use)**: Focused on Web and terminal interactions, removing OS-specific mouse/keyboard control bindings.
- ❌ **Removed Quant-Specific Workflows (WorldQuant)**: Stripped out domain-specific rigid validation logic (like Submission Contracts), returning to a general-purpose prompt-driven architecture.

## Architecture

- [Project architecture](docs/architecture.md) explains the top-level runtime layers and ownership boundaries.
- [Cortex package guide](cortex/README.md) explains the core agent runtime, extension points, and high-risk files.

## Run Targets

### Backend + WebUI

Use this for the main local product experience.

```bash
./start.sh
```

Useful variants:

```bash
./start.sh daemon
./start.sh status
./start.sh stop
./start.sh restart
```

The backend serves:

- WebUI at `/`
- OpenAPI docs at `/docs`
- REST and SSE APIs under `/v1/*`

By default, debug routes are disabled. Set `MIMOSA_ENABLE_DEBUG_ROUTES=1` only when you explicitly need them in a local environment.

### Flutter App

The Flutter client lives in [app/README.md](app/README.md).

The short version:

1. Start the backend first.
2. Launch the app with Flutter.
3. In the app settings, set:
   - backend URL
   - Bearer token from `.cortex/auth_token`

Use these backend URLs depending on where the app runs:

- Same machine: `http://127.0.0.1:8000`
- Android emulator: `http://10.0.2.2:8000`
- Physical phone on the same LAN: `http://<your-computer-ip>:8000`

### Desktop Shell

The Tauri shell loads the local Mimosa WebUI from `http://localhost:8000`, so the backend must already be running before you start the desktop app.

```bash
./start.sh
cd desktop
npm install
npm run tauri dev
```

More details are in [desktop/README.md](desktop/README.md).

### WeChat Bridge

The WeChat bridge forwards messages into the local Mimosa backend.

```bash
cd wechat
npm install
npm start
```

Notes:

- if `wechat/.env` is missing, `./start.sh` will create it automatically from `wechat/.env.example`, or fall back to `CORTEX_API_BASE=http://127.0.0.1:8000`
- on first launch the bridge prints an iLink QR code for login
- `./start.sh` can manage the WeChat bridge alongside the backend



```bash
npm install
npm start
```

Notes:


## Authentication

All non-public API routes require a Bearer token.

Token priority:

1. `CORTEX_API_KEY`
2. `.cortex/auth_token`
3. auto-generate on first startup

Examples:

```bash
curl -H "Authorization: Bearer YOUR_TOKEN" http://127.0.0.1:8000/v1/models
curl "http://127.0.0.1:8000/v1/models?token=YOUR_TOKEN"
```

Public or special-case paths:

- `GET /health`
- `GET /`
- `GET /webui/*`
- `GET /v1/auth/token` for loopback clients only
- `POST /v1/auth/verify`

## Project Structure

```text
.
├── server.py          # FastAPI entry point
├── start.sh           # launcher wrapper → scripts/start.sh
├── cortex/            # agent runtime
├── host/              # Mimosa

[简体中文](README.md) | [English](README_en.md)
State bootstrap
├── routes/            # API route modules
├── scripts/           # ops scripts (start, deploy, launchd)
├── webui/             # browser UI
├── app/               # Flutter client
├── desktop/           # Tauri shell
├── wechat/            # WeChat bridge
├── docs/              # architecture, rules, guides
└── tests/
```

## Testing

Run the Python test suite:

```bash
python -m pytest tests/ -v
```

The Flutter app has its own tests under `app/test/`.

## Environment Variables

Common variables:

| Variable | Description |
|----------|-------------|
| `ACTIVE_PROVIDER` | Selected provider profile from `.env` |
| `{PROVIDER}_API_KEY` | API key for the selected provider |
| `{PROVIDER}_API_BASE` | Optional compatible API endpoint |
| `{PROVIDER}_MODELS` | Optional comma-separated model list |
| `PORT` | Backend port, default `8000` |
| `CORTEX_API_KEY` | Explicit Bearer token for API access |
| `CORTEX_PUBLIC_BASE_URL` | Public server URL used in generated links |
| `MIMOSA_ENABLE_DEBUG_ROUTES` | Enables debug routes when set to `1` |

See [SECURITY.md](SECURITY.md) for disclosure guidance.
