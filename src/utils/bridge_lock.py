"""Cross-process lock ensuring only one Xiaozhi MCP WebSocket bridge runs at a time."""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOCK_FILENAME = "mcp_bridge.lock"
_THREAD_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _lock_path(data_dir: Path) -> Path:
    p = Path(data_dir).resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p / _LOCK_FILENAME


def _is_live_xiaodesk_pid(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        import psutil

        if not psutil.pid_exists(pid):
            return False
        proc = psutil.Process(pid)
        name = (proc.name() or "").lower()
        if "python" not in name and "xiaodesk" not in name:
            return False
        cmd = " ".join(proc.cmdline() or []).lower()
        return ("xiaodesk" in cmd) or ("main.py" in cmd) or ("unittest" in cmd)
    except Exception:
        return False


def get_bridge_lock_info(data_dir: Path) -> dict[str, Any] | None:
    """Return active lock dict if held by a live XiaoDesk process, else None."""
    path = _lock_path(data_dir)
    if not path.is_file():
        return None
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        pid = int(info.get("pid") or 0)
        if _is_live_xiaodesk_pid(pid):
            return info
    except Exception:
        pass
    return None


def acquire_bridge_lock(data_dir: Path, *, owner: str = "desktop") -> tuple[bool, dict[str, Any]]:
    """Claim the single-bridge lock unless another live process already holds it."""
    with _THREAD_LOCK:
        path = _lock_path(data_dir)
        cur = get_bridge_lock_info(data_dir)
        my_pid = os.getpid()
        if cur is not None and int(cur.get("pid") or 0) != my_pid:
            return False, cur
        info = {
            "pid": my_pid,
            "owner": str(owner or "desktop"),
            "started_at": _now_iso(),
            "ts": int(time.time()),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        return True, info


def release_bridge_lock(data_dir: Path) -> None:
    """Release lock strictly if held by the current process."""
    with _THREAD_LOCK:
        path = _lock_path(data_dir)
        if not path.is_file():
            return
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
            if int(info.get("pid") or 0) == os.getpid():
                path.unlink(missing_ok=True)
        except Exception:
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
