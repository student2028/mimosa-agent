#!/bin/bash
# Root wrapper — implementation lives in scripts/start.sh
exec "$(cd "$(dirname "$0")" && pwd)/scripts/start.sh" "$@"
