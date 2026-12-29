"""Thin native Windows Desktop UI shell (PyWebView WebView2 + pystray System Tray) attached to XiaoDesk Worker."""

from __future__ import annotations

import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

_SINGLETON_MUTEX_NAME = "Local\\XiaoDeskDesktopSingleton"
_SHOW_EVENT_NAME = "Local\\XiaoDeskDesktopShowEvent"

from src.desktop_app.worker import (
    ensure_worker_running,
    get_live_worker,
    resolve_worker_data_dir,
    stop_worker,
    worker_api_call,
)
from src.logging import get_logger
from src.utils.user_hub import ensure_user_hub, open_in_file_manager

logger = get_logger("desktop_app")

_ICON_PATH = Path(__file__).resolve().parent / "static" / "xiaodesk.ico"


def _make_tray_icon(color_hex: str = "#7C3AED"):
    from PIL import Image, ImageDraw

    if _ICON_PATH.is_file():
        try:
            return Image.open(_ICON_PATH).convert("RGBA")
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=16, fill=color_hex)
    draw.ellipse((20, 20, 44, 44), fill="#FFFFFF")
    draw.ellipse((27, 27, 37, 37), fill=color_hex)
    return img


def _signal_existing_instance() -> bool:
    """Ask the running (possibly hidden-to-tray) XiaoDesk UI instance to restore its window."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.SetEvent.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    EVENT_MODIFY_STATE = 0x0002
    ev = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, _SHOW_EVENT_NAME)
    if not ev:
        return False
    try:
        return bool(kernel32.SetEvent(ev))
    finally:
        kernel32.CloseHandle(ev)


def _create_show_event() -> Any:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    return kernel32.CreateEventW(None, False, False, _SHOW_EVENT_NAME)


def _bring_window_to_front(window: Any) -> None:
    try:
        window.show()
    except Exception:
        pass
    try:
        window.restore()
    except Exception:
        pass
    try:
        from src.mcp.tools.desktop.service import focus_process_window_win32

        focus_process_window_win32(["XiaoDesk Desktop"], timeout_seconds=1.0)
    except Exception:
        pass


def _acquire_single_instance_lock() -> tuple[bool, Any]:
    """Ensure only one XiaoDesk Desktop UI window runs at a time."""
    if sys.platform != "win32":
        return True, None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    mutex = kernel32.CreateMutexW(None, False, _SINGLETON_MUTEX_NAME)
    if not mutex:
        return True, None
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(mutex)
        return False, None
    return True, mutex


def _release_single_instance_lock(mutex: Any) -> None:
    if mutex and sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle(mutex)
        except Exception:
            pass


def launch_desktop_app(config_path: Path, config: dict[str, Any] | None = None, *, browser_only: bool = False) -> int:
    """Attach UI window to the persistent Background Worker (starts it silently if not yet running)."""
    ok_lock, inst_mutex = _acquire_single_instance_lock()
    if not ok_lock:
        signaled = _signal_existing_instance()
        try:
            from src.mcp.tools.desktop.service import focus_process_window_win32

            focus_process_window_win32(["XiaoDesk Desktop"], timeout_seconds=1.0)
        except Exception:
            pass
        logger.info("XiaoDesk Desktop sudah terbuka (signaled=%s) — memulihkan & memfokuskan jendela aktif.", signaled)
        return 0
    try:
        return _launch_thin_ui(config_path, config=config, browser_only=browser_only)
    finally:
        _release_single_instance_lock(inst_mutex)


def _launch_thin_ui(config_path: Path, config: dict[str, Any] | None = None, *, browser_only: bool = False) -> int:
    cfg = config or {}
    hub = ensure_user_hub(cfg)
    data_dir = resolve_worker_data_dir(cfg)
    worker_info = ensure_worker_running(config_path, cfg)
    url = str(worker_info["url"])
    logger.info("XiaoDesk Desktop UI attached to Worker PID %s at %s", worker_info.get("pid"), url)

    if browser_only:
        print(f"XiaoDesk Desktop (mode browser): {url}")
        print(f"Worker latar belakang aktif (PID {worker_info.get('pid')}) — WhatsApp & MCP tetap hidup saat tab ditutup.")
        print("Ketik 'xiaodesk worker stop' jika ingin menghentikan Worker sepenuhnya.")
        webbrowser.open(url)
        return 0

    try:
        import webview
    except ImportError:
        logger.warning("pywebview belum terpasang — membuka di browser lokal: %s", url)
        webbrowser.open(url)
        return 0

    window = webview.create_window(
        "XiaoDesk Desktop",
        url=url,
        width=1320,
        height=820,
        min_size=(960, 640),
        background_color="#F8F7FC",
    )

    tray_icon = None
    quitting_ui = threading.Event()
    show_event = _create_show_event()

    def _watch_show_event() -> None:
        if not show_event or sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        try:
            while not quitting_ui.is_set():
                res = kernel32.WaitForSingleObject(show_event, 400)
                if res == 0 and not quitting_ui.is_set():
                    _bring_window_to_front(window)
        finally:
            try:
                kernel32.CloseHandle(show_event)
            except Exception:
                pass

    def _close_ui_only() -> None:
        nonlocal tray_icon
        quitting_ui.set()
        if tray_icon is not None:
            try:
                tray_icon.stop()
            except Exception:
                pass
        try:
            window.destroy()
        except Exception:
            pass

    def _stop_worker_and_quit() -> None:
        try:
            stop_worker(data_dir)
        except Exception:
            pass
        _close_ui_only()

    def _split_screen() -> None:
        live = get_live_worker(data_dir)
        if live is not None:
            try:
                worker_api_call(live, "POST", "/api/ego/split", {}, timeout=5.0)
            except Exception:
                pass

    def _minimize_pref() -> bool:
        live = get_live_worker(data_dir)
        if live is None:
            return False
        try:
            res = worker_api_call(live, "GET", "/api/settings", timeout=1.5)
            return bool(res.get("minimize_to_tray", True))
        except Exception:
            return True

    def _on_closing():
        # Closing the window hides to tray if enabled; even when fully closed, the Background Worker stays alive!
        if not quitting_ui.is_set() and _minimize_pref() and tray_icon is not None:
            window.hide()
            return False
        return True

    window.events.closing += _on_closing

    def _start_tray() -> None:
        nonlocal tray_icon
        try:
            import pystray

            mcp_ok = bool(str(cfg.get("mcp_endpoint") or "").strip())
            icon_color = "#7C3AED" if mcp_ok else "#9CA3AF"
            menu = pystray.Menu(
                pystray.MenuItem("Buka XiaoDesk", lambda: _bring_window_to_front(window), default=True),
                pystray.MenuItem("Mode Split-Screen (Ego Lite)", lambda: _split_screen()),
                pystray.MenuItem("Buka Folder Output", lambda: hub["output"].exists() and open_in_file_manager(hub["output"])),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Tutup Jendela (Worker tetap aktif)", lambda: _close_ui_only()),
                pystray.MenuItem("Hentikan Worker & Keluar", lambda: _stop_worker_and_quit()),
            )
            tray_icon = pystray.Icon("xiaodesk", _make_tray_icon(icon_color), "XiaoDesk Desktop (Worker Aktif)", menu)
            tray_icon.run()
        except Exception as exc:
            logger.debug("System tray unavailable: %s", exc)

    threading.Thread(target=_watch_show_event, daemon=True).start()
    threading.Thread(target=_start_tray, daemon=True).start()
    try:
        webview.start(debug=False, icon=str(_ICON_PATH) if _ICON_PATH.is_file() else None)
    finally:
        quitting_ui.set()
        if tray_icon is not None:
            try:
                tray_icon.stop()
            except Exception:
                pass
        # Intentionally DO NOT stop the Background Worker here so WhatsApp & MCP remain connected!
    return 0
