#!/usr/bin/env bash
# Run the Claude Code (cc) CLI directly against the active LLM provider.
# No proxy needed — env vars are resolved from .env / ACTIVE_PROVIDER.

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# Load .env if present
[ -f "$REPO_ROOT/.env" ] && set -a && source "$REPO_ROOT/.env" && set +a

# Resolve ACTIVE_PROVIDER → API_KEY / API_BASE (portable uppercase; bash 3.x has no ${var^^})
PROVIDER=""
if [ -n "${ACTIVE_PROVIDER:-}" ]; then
  PROVIDER=$(printf '%s' "$ACTIVE_PROVIDER" | tr '[:lower:]' '[:upper:]')
fi
if [ -n "$PROVIDER" ]; then
    KEY_VAR="${PROVIDER}_API_KEY"
    BASE_VAR="${PROVIDER}_API_BASE"
    API_KEY="${!KEY_VAR}"
    API_BASE="${!BASE_VAR}"
fi

# Strip trailing /v1 from API_BASE if present (OpenAI-style); TS uses base + /chat/completions
API_BASE="${API_BASE%/}"
API_BASE="${API_BASE%/v1}"

export CLAUDE_CODE_OPENAI_PROXY=1
export CLAUDE_CODE_OPENAI_BASE_URL="${API_BASE}"
export CLAUDE_CODE_OPENAI_API_KEY="${API_KEY}"
export OPENAI_API_KEY="${API_KEY}"
export ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-anthropic-dummy-key}"

# Telemetry suppression
export CLAUDE_CODE_DISABLE_TELEMETRY=1
export CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
export DO_NOT_TRACK=1

echo "🤖 cc CLI → ${CLAUDE_CODE_OPENAI_BASE_URL} (provider: ${ACTIVE_PROVIDER:-default})"
node "$REPO_ROOT/refer/claw-code/dist/cli.mjs" "$@"
