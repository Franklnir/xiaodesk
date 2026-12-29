"""Persistent XiaoDesk Background Worker daemon shared by Desktop App and Terminal CLI.

The Worker is the single owner of:
- Local 127.0.0.1 HTTP API server (with CSRF token & req_id tracing)
- Xiaozhi Cloud MCP WebSocket bridge (never duplicated!)
- WhatsApp Baileys output-only bridge (stays connected when UI window closes!)
- Shared SQLite + FTS5 database, DAG WorkflowRunner, and Ego Lite service

Desktop App (PyWebView / browser) and Terminal CLI (`xiaodesk ...`) both attach
to this single Worker so they complement each other in real time and never kill
or conflict with one another.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.logging import get_logger
from src.utils.user_hub import ensure_user_hub

logger = get_logger("worker")

_WORKER_STATE_FILE = "worker_state.json"
_SUBPROCESS_KW = (
    {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    if sys.platform == "win32"
    else {"start_new_session": True}
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def resolve_worker_data_dir(config: dict[str, Any] | None = None) -> Path:
    hub = ensure_user_hub(config or {})
    data_dir = Path(hub["home"]) / "Data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def worker_state_path(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / _WORKER_STATE_FILE


def write_worker_state(data_dir: Path, payload: dict[str, Any]) -> Path:
    path = worker_state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def read_worker_state(data_dir: Path) -> dict[str, Any] | None:
    path = worker_state_path(data_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def clear_worker_state(data_dir: Path, *, expected_pid: int | None = None) -> None:
    path = worker_state_path(data_dir)
    if not path.is_file():
        return
    if expected_pid is not None:
        cur = read_worker_state(data_dir)
        if cur and int(cur.get("pid") or 0) != int(expected_pid):
            return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def worker_api_call(
    info: dict[str, Any],
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float = 3.0,
) -> dict[str, Any]:
    url = str(info.get("url") or "").rstrip("/") + path
    tok = str(info.get("token") or "")
    headers = {"X-XiaoDesk-Token": tok}
    raw_body = None
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=raw_body, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil

        return bool(psutil.pid_exists(pid))
    except Exception:
        return True


def get_live_worker(data_dir: Path) -> dict[str, Any] | None:
    """Return active Worker state dict if running & responding to /api/worker/ping, else None."""
    info = read_worker_state(data_dir)
    if not info:
        return None
    pid = int(info.get("pid") or 0)
    if not _pid_alive(pid):
        clear_worker_state(data_dir, expected_pid=pid)
        return None
    if not info.get("url") or not info.get("token"):
        clear_worker_state(data_dir, expected_pid=pid)
        return None
    try:
        ping = worker_api_call(info, "GET", "/api/worker/ping", timeout=1.5)
        if ping.get("alive"):
            return info
    except Exception:
        pass
    return None


def _acquire_worker_mutex() -> tuple[bool, Any]:
    if sys.platform != "win32":
        return True, None
    import ctypes

    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, "Local\\XiaoDeskWorkerSingleton")
    if not mutex:
        return True, None
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(mutex)
        return False, None
    return True, mutex


def _release_worker_mutex(mutex: Any) -> None:
    if mutex and sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(mutex)
        except Exception:
            pass


def _pick_python_runner() -> str:
    py_exe = Path(sys.executable)
    if sys.platform == "win32":
        pyw = py_exe.with_name("pythonw.exe")
        if pyw.is_file():
            return str(pyw)
    return str(py_exe)


def ensure_worker_running(
    config_path: Path,
    config: dict[str, Any] | None = None,
    *,
    timeout: float = 18.0,
) -> dict[str, Any]:
    """Attach to running XiaoDesk Worker or spawn one silently in the background."""
    data_dir = resolve_worker_data_dir(config)
    live = get_live_worker(data_dir)
    if live is not None:
        return live

    main_py = Path(__file__).resolve().parents[2] / "main.py"
    runner = _pick_python_runner()
    cmd = [runner, str(main_py), "worker", "run", "--config", str(Path(config_path).resolve())]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    subprocess.Popen(
        cmd,
        cwd=str(main_py.parent),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **_SUBPROCESS_KW,
    )

    deadline = time.monotonic() + max(5.0, float(timeout))
    while time.monotonic() < deadline:
        live = get_live_worker(data_dir)
        if live is not None:
            return live
        time.sleep(0.25)
    raise RuntimeError("Timeout menunggu XiaoDesk Worker latar belakang siap.")


def stop_worker(data_dir: Path, *, timeout: float = 6.0) -> tuple[bool, str]:
    """Cleanly stop the running Background Worker (including MCP bridge & WA bridge)."""
    live = get_live_worker(data_dir)
    if live is None:
        clear_worker_state(data_dir)
        return False, "Worker tidak sedang berjalan."
    pid = int(live.get("pid") or 0)
    try:
        worker_api_call(live, "POST", "/api/worker/shutdown", {"confirm": True}, timeout=3.0)
    except Exception:
        pass
    deadline = time.monotonic() + max(2.0, float(timeout))
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            clear_worker_state(data_dir, expected_pid=pid)
            return True, f"Worker (PID {pid}) dihentikan dengan bersih."
        time.sleep(0.2)
    # Fallback terminate if HTTP shutdown did not exit in time
    try:
        import psutil

        if psutil.pid_exists(pid):
            proc = psutil.Process(pid)
            proc.terminate()
            proc.wait(timeout=3.0)
    except Exception:
        pass
    clear_worker_state(data_dir, expected_pid=pid)
    return True, f"Worker (PID {pid}) dihentikan."


def get_worker_status(data_dir: Path) -> dict[str, Any]:
    """Return live status dict combining worker metadata, MCP bridge, WA bridge, and tool count."""
    live = get_live_worker(data_dir)
    if live is None:
        return {"running": False, "pid": 0, "url": "", "message": "Worker belum aktif."}
    try:
        st = worker_api_call(live, "GET", "/api/worker/status", timeout=3.0)
        return {"running": True, "url": live.get("url", ""), **st}
    except Exception as exc:
        return {"running": True, "pid": int(live.get("pid") or 0), "url": live.get("url", ""), "error": str(exc)}


def run_worker_daemon(config_path: Path, config: dict[str, Any] | None = None) -> int:
    """Run the persistent XiaoDesk Worker daemon (blocks until shutdown signal)."""
    from src.desktop_app.api_server import DesktopAppState, start_desktop_api

    ok_lock, mutex = _acquire_worker_mutex()
    if not ok_lock:
        logger.info("XiaoDesk Worker sudah berjalan di proses lain.")
        return 0

    state: DesktopAppState | None = None
    httpd = None
    try:
        state = DesktopAppState(config_path, config=config, auto_start_bridge=True)
        state.is_worker = True
        httpd, url = start_desktop_api(state, port=0)
        port = httpd.server_address[1]
        worker_info = {
            "pid": os.getpid(),
            "port": port,
            "url": url,
            "token": state.session_token,
            "started_at": _now_iso(),
            "config_path": str(Path(config_path).resolve()),
        }
        write_worker_state(state.data_dir, worker_info)
        logger.info("XiaoDesk Worker ready at %s (PID %d, data: %s)", url, os.getpid(), state.data_dir)

        try:
            while not state._shutdown_event.is_set():
                state._shutdown_event.wait(timeout=0.5)
        except KeyboardInterrupt:
            logger.info("XiaoDesk Worker stopped by keyboard interrupt.")
        return 0
    finally:
        if state is not None:
            clear_worker_state(state.data_dir, expected_pid=os.getpid())
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        if state is not None:
            try:
                state.shutdown()
            except Exception:
                pass
        _release_worker_mutex(mutex)
