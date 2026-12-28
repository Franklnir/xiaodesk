#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

if [[ -x ".venv/bin/python" ]]; then
  exec ".venv/bin/python" main.py doctor
else
  exec python3 main.py doctor
fi
