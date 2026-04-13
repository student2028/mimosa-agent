# Mimosa Desktop

This directory contains the Tauri desktop shell for Mimosa.

## How It Works

The desktop app does not bundle a separate frontend build. It loads the Mimosa WebUI from a running local backend at `http://localhost:8000`.

That means you must start the backend before launching Tauri.

## Run Locally

From the repository root:

```bash
./start.sh
```

From this directory:

```bash
npm install
npm run tauri dev
```

## Requirements

- Node.js 18+
- Rust toolchain and Tauri build prerequisites for your platform
- A running Mimosa backend on `http://localhost:8000`

If you need a different port or host, update `src-tauri/tauri.conf.json` to match your backend URL and CSP rules.
