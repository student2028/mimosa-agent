#!/usr/bin/env bash
# start.sh - Launch the AFCP Sidecar Daemon (repo root must be on PYTHONPATH)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# Package lives at <repo>/afcp/ — import afcp requires cwd = repository root
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

echo "=========================================="
echo "Starting AFCP Sidecar Daemon (Worker Mode)"
echo "Repo: $REPO_ROOT"
echo "Watching: ~/.agent-tasks/inbox/"
echo "Optional: AFCP_STALE_CLAIM_SECONDS=86400 (reclaim stuck claimed tasks)"
echo "Press Ctrl+C to gracefully stop."
echo "=========================================="

if command -v uv &>/dev/null; then
  exec uv run python -m afcp.daemon
else
  exec python3 -m afcp.daemon
fi
