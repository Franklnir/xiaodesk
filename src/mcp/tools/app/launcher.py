"""统一的应用程序启动器.

根据系统自动选择对应的启动器实现。
"""

import asyncio
import platform
from typing import Any

from src.logging import get_logger
from src.utils.platform_support import (
    EGO_DOWNLOAD_URL,
    EGO_INSTALL_ADVICE,
    find_ego_binary,
    find_ego_gui_binary,
)

from .utils import classify_browser_request, find_best_matching_app

logger = get_logger()


def _focus_hints_for_app(app_name: str, app_path: str = "") -> list[str]:
    low = f"{app_name} {app_path}".lower()
    if "ego" in low:
        return ["ego.exe", "ego lite"]
    if any(k in low for k in ("wt.exe", "windows terminal", "terminal")):
        return ["windowsterminal.exe", "wt.exe", "windows terminal", "powershell", "cmd.exe"]
    if "powershell" in low:
        return ["windowsterminal.exe", "powershell.exe", "pwsh.exe", "windows powershell"]
    if "cmd" in low or "command prompt" in low:
        return ["windowsterminal.exe", "cmd.exe", "command prompt"]
    hints: list[str] = []
    if app_path:
        from pathlib import Path

        stem = Path(app_path).name
        if stem:
            hints.append(stem)
    if app_name.strip():
        hints.append(app_name.strip())
    return hints


async def _try_focus_launched(app_name: str, app_path: str = "") -> bool:
    if platform.system() != "Windows":
        return False
    try:
        from src.mcp.tools.desktop.service import focus_process_window_win32

        hints = _focus_hints_for_app(app_name, app_path)
        win = await asyncio.to_thread(
            focus_process_window_win32, hints, timeout_seconds=4.5
        )
        return bool(win and win.get("is_foreground"))
    except Exception as exc:
        logger.debug("[AppLauncher] Auto-focus window skipped: %s", exc)
        return False


async def launch_application(args: dict[str, Any]) -> dict[str, Any]:
    try:
        app_name = str(args.get("app_name") or "").strip()
        if not app_name:
            return {"status": "error", "success": False, "message": "Nama aplikasi tidak boleh kosong."}

        logger.info(f"[AppLauncher] 尝试启动应用程序: {app_name}")
        kind = classify_browser_request(app_name)

        if kind == "other_browser":
            ego_ready = bool(find_ego_gui_binary() or find_ego_binary())
            extra = "" if ego_ready else f" {EGO_INSTALL_ADVICE}"
            return {
                "status": "error",
                "success": False,
                "blocked_browser": app_name,
                "download_url": None if ego_ready else EGO_DOWNLOAD_URL,
                "message": (
                    f"XiaoDesk dikhususkan hanya untuk browser Ego Lite; '{app_name}' tidak diizinkan. "
                    f"Gunakan app_name='Ego Lite' (atau tool ego.open untuk membuka website).{extra}"
                ),
            }

        if kind == "ego":
            ego_gui = find_ego_gui_binary()
            if not ego_gui:
                if find_ego_binary():
                    return {
                        "status": "error",
                        "success": False,
                        "download_url": EGO_DOWNLOAD_URL,
                        "message": (
                            "Executable GUI Ego Lite tidak ditemukan (hanya ego-browser CLI yang terdeteksi). "
                            f"Instal ulang dari {EGO_DOWNLOAD_URL}."
                        ),
                    }
                return {
                    "status": "error",
                    "success": False,
                    "download_url": EGO_DOWNLOAD_URL,
                    "message": EGO_INSTALL_ADVICE,
                }
            success = await _launch_by_name(ego_gui)
            focused = await _try_focus_launched("Ego Lite", ego_gui) if success else False
            if success:
                logger.info(f"[AppLauncher] 成功启动应用程序: Ego Lite (focused={focused})")
                return {
                    "status": "success",
                    "success": True,
                    "app": "Ego Lite",
                    "path": ego_gui,
                    "focused": focused,
                    "message": "Ego Lite dibuka dan ditampilkan di layar utama." if focused else "Ego Lite berhasil dibuka.",
                }
            return {
                "status": "error",
                "success": False,
                "app": "Ego Lite",
                "message": "Gagal membuka Ego Lite.",
            }

        matched_app = await _find_matching_application(app_name)
        app_path = ""
        display = app_name
        if matched_app:
            display = matched_app.get("display_name", matched_app.get("name", app_name))
            app_path = str(matched_app.get("path") or "")
            logger.info(f"[AppLauncher] 找到匹配的应用程序: {display}")
            success = await _launch_matched_app(matched_app, app_name)
        else:
            logger.info(f"[AppLauncher] 未找到精确匹配，使用原始名称: {app_name}")
            success = await _launch_by_name(app_name)

        if success:
            focused = await _try_focus_launched(app_name, app_path)
            logger.info(f"[AppLauncher] 成功启动应用程序: {app_name} (focused={focused})")
            return {
                "status": "success",
                "success": True,
                "app": display,
                "focused": focused,
                "message": (
                    f"{display} dibuka dan difokuskan di layar utama."
                    if focused
                    else f"{display} berhasil dibuka."
                ),
            }

        logger.warning(f"[AppLauncher] 启动应用程序失败: {app_name}")
        return {
            "status": "error",
            "success": False,
            "app": app_name,
            "message": f"Gagal membuka aplikasi '{app_name}'.",
        }

    except Exception as e:
        logger.error(f"[AppLauncher] 启动应用程序失败: {e}", exc_info=True)
        return {"status": "error", "success": False, "message": str(e)}


async def _find_matching_application(app_name: str) -> dict[str, Any] | None:
    try:
        return await find_best_matching_app(app_name, "installed")
    except Exception as e:
        logger.warning(f"[AppLauncher] 查找匹配应用程序时出错: {e}", exc_info=True)
        return None


async def _launch_matched_app(matched_app: dict[str, Any], original_name: str) -> bool:
    try:
        app_type = matched_app.get("type", "unknown")
        app_path = matched_app.get("path", matched_app.get("name", original_name))
        system = platform.system()

        if system == "Windows":
            if app_type == "uwp":
                from .launcher_windows import launch_uwp_app_by_path

                return await asyncio.to_thread(launch_uwp_app_by_path, app_path)
            elif app_type == "shortcut" and app_path.endswith(".lnk"):
                from .launcher_windows import launch_shortcut

                return await asyncio.to_thread(launch_shortcut, app_path)

        return await _launch_by_name(app_path)

    except Exception as e:
        logger.error(f"[AppLauncher] 启动匹配应用失败: {e}", exc_info=True)
        return False


async def _launch_by_name(app_name: str) -> bool:
    try:
        system = platform.system()

        if system == "Windows":
            from .launcher_windows import launch_application

            return await asyncio.to_thread(launch_application, app_name)
        elif system == "Darwin":
            from .launcher_mac import launch_application

            return await asyncio.to_thread(launch_application, app_name)
        else:
            logger.error(f"[AppLauncher] Unsupported OS (Windows/macOS only): {system}")
            return False

    except Exception as e:
        logger.error(f"[AppLauncher] 启动应用程序失败: {e}", exc_info=True)
        return False
