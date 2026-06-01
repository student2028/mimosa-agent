#!/usr/bin/env bash
# 将本仓库同步到远程（默认 wqb 腾讯云）。不覆盖远程 .env；不碰运行时目录。
set -euo pipefail
REMOTE="${1:-wqb@43.142.141.43}"
DEST="${2:-/home/wqb/mimosa-agent}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

rsync -avz --delete \
  --exclude '.venv' \
  --exclude '__pycache__' \
  --exclude '.pytest_cache' \
  --exclude 'node_modules' \
  --exclude 'desktop/src-tauri/target' \
  --exclude '.git' \
  --exclude '*.pyc' \
  --exclude 'app/.dart_tool' \
  --exclude 'app/build' \
  --exclude 'wechat/node_modules' \
  --exclude '.env' \
  --exclude 'wechat/.env' \
  --exclude '.cortex' \
  --exclude 'logs' \
  --exclude 'sandbox' \
  -e 'ssh -o BatchMode=yes' \
  "$ROOT/" \
  "$REMOTE:$DEST/"

echo "Synced $ROOT -> $REMOTE:$DEST (remote .env and .cortex/ left untouched)"
