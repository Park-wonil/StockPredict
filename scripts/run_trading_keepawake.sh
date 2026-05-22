#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="python3"
if [[ -x "$ROOT_DIR/trading_bot/.venv/bin/python" ]]; then
  PYTHON_BIN="$ROOT_DIR/trading_bot/.venv/bin/python"
fi

cd "$ROOT_DIR"

if command -v caffeinate >/dev/null 2>&1; then
  exec caffeinate -dimsu "$PYTHON_BIN" main.py --web "$@"
fi

echo "warning: macOS caffeinate command not found; running without sleep prevention" >&2
exec "$PYTHON_BIN" main.py --web "$@"
