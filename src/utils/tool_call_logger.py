"""Persistent JSONL audit log for MCP tool calls triggered by Xiaozhi ESP32."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.utils.resource_finder import get_log_dir

_LOCK = threading.Lock()


def _log_path(log_dir: Path | None = None) -> Path:
    base = log_dir if log_dir is not None else get_log_dir()
    base.mkdir(parents=True, exist_ok=True)
    return base / "tool_calls.jsonl"


def record_tool_call(
    tool_name: str,
    *,
    success: bool,
    duration_ms: int = 0,
    error: str = "",
    summary: str = "",
    log_dir: Path | None = None,
) -> dict[str, Any]:
    entry = {
        "ts": datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S"),
        "tool": str(tool_name or "unknown"),
        "status": "success" if success else "failed",
        "duration_ms": max(0, int(duration_ms)),
        "error": str(error or "")[:300],
        "summary": str(summary or "")[:200],
    }
    try:
        path = _log_path(log_dir)
        with _LOCK:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return entry
