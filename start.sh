#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

if [[ -x ".venv/bin/python" ]]; then
  PYTHON_BIN=".venv/bin/python"
else
  PYTHON_BIN="python3"
fi

if [[ $# -eq 0 ]]; then
  exec "$PYTHON_BIN" main.py start
else
  exec "$PYTHON_BIN" main.py "$@"
fi
