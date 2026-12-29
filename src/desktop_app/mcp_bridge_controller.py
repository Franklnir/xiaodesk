"""Embedded Xiaozhi Cloud MCP WebSocket bridge controller for XiaoDesk Desktop App."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from src.bridge.ws_bridge import mask_endpoint_url, run_websocket_bridge, validate_endpoint_url
from src.mcp.mcp_server import McpServer
from src.utils.bridge_lock import acquire_bridge_lock, get_bridge_lock_info, release_bridge_lock


class EmbeddedMcpBridge:
    """Runs the outbound Xiaozhi MCP WebSocket bridge inside Desktop App (zero terminal needed)."""

    def __init__(self, *, server: McpServer, data_dir: Path) -> None:
        self._server = server
        self._data_dir = Path(data_dir).resolve()
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._endpoint = ""
        self._state = "disconnected"  # disconnected | connecting | connected | reconnecting | conflict | error
        self._message = "Bridge belum diaktifkan."

    def _set_status(self, state: str, message: str) -> None:
        with self._lock:
            self._state = state
            self._message = message

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
            ep_preview = mask_endpoint_url(self._endpoint) if self._endpoint else ""
            holder = get_bridge_lock_info(self._data_dir)
            return {
                "state": self._state,
                "message": self._message,
                "running": running,
                "endpoint_preview": ep_preview,
                "tools_count": len(self._server.tools),
                "lock_holder": holder,
            }

    def start(self, endpoint_url: str, *, initial_backoff: float = 1.0, max_backoff: float = 30.0) -> dict[str, Any]:
        ep = (endpoint_url or "").strip()
        ok_url, err = validate_endpoint_url(ep)
        if not ok_url:
            self._set_status("error", err)
            return self.status()

        with self._lock:
            if self._thread is not None and self._thread.is_alive() and self._endpoint == ep:
                return self.status()

        # Stop any previous embedded session first
        self.stop()

        acquired, holder = acquire_bridge_lock(self._data_dir, owner="desktop")
        if not acquired:
            owner = holder.get("owner", "cli")
            pid = holder.get("pid", "?")
            self._set_status(
                "conflict",
                f"Bridge sudah aktif di proses lain ({owner}, PID {pid}). Tutup terminal 'xiaodesk start' dulu agar tidak bentrok.",
            )
            return self.status()

        self._endpoint = ep
        self._set_status("connecting", f"Menghubungkan ke {mask_endpoint_url(ep)}...")
        ready = threading.Event()

        def _worker() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            with self._lock:
                self._loop = loop
            try:
                task = loop.create_task(
                    run_websocket_bridge(
                        self._server,
                        ep,
                        initial_backoff=initial_backoff,
                        max_backoff=max_backoff,
                        fail_fast_initial=True,
                        on_status=self._set_status,
                    )
                )
                with self._lock:
                    self._task = task
                ready.set()
                loop.run_until_complete(task)
            except asyncio.CancelledError:
                self._set_status("disconnected", "Bridge dihentikan.")
            except Exception as exc:
                self._set_status("error", str(exc))
            finally:
                with self._lock:
                    self._task = None
                    self._loop = None
                try:
                    pending = asyncio.all_tasks(loop)
                    for t in pending:
                        t.cancel()
                    if pending:
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    loop.close()
                except Exception:
                    pass
                release_bridge_lock(self._data_dir)
                ready.set()

        th = threading.Thread(target=_worker, name="XiaoDeskMcpBridge", daemon=True)
        with self._lock:
            self._thread = th
        th.start()
        ready.wait(timeout=2.0)
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            loop = self._loop
            task = self._task
            th = self._thread
        if loop is not None and task is not None and not task.done():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except Exception:
                pass
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=3.0)
        with self._lock:
            self._thread = None
            self._loop = None
            self._task = None
            if self._state != "conflict":
                self._state = "disconnected"
                self._message = "Bridge dihentikan."
        release_bridge_lock(self._data_dir)
        return self.status()
