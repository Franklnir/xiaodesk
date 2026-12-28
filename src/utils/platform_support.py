"""OS detection and support guard (Windows and macOS only, powered by Ego Lite)."""

from __future__ import annotations

import os
import platform
import shutil
import sys
from pathlib import Path
from typing import Any

SUPPORTED_PLATFORMS = ("windows", "macos")
EGO_DOWNLOAD_URL = "https://lite.ego.app/download"

EGO_INSTALL_ADVICE = (
    "Ego Lite (ego-browser) belum terpasang. Instal dari "
    f"{EGO_DOWNLOAD_URL} untuk mengaktifkan kontrol browser ego.*."
)

UNSUPPORTED_OS_MSG = (
    "XiaoDesk hanya mendukung Windows dan macOS (Linux tidak didukung karena tidak tersedia Ego Lite)."
)


def get_os_name(platform_name: str | None = None) -> str:
    raw = (platform_name or sys.platform).lower()
    if raw.startswith("win"):
        return "windows"
    if raw == "darwin" or raw.startswith("mac"):
        return "macos"
    return raw


def is_supported_os(platform_name: str | None = None) -> bool:
    return get_os_name(platform_name) in SUPPORTED_PLATFORMS


def _is_ego_explicitly_disabled() -> bool:
    flag = (
        os.environ.get("XIAODESK_DISABLE_EGO")
        or os.environ.get("XIAOVOX_DISABLE_EGO")
        or ""
    ).strip().lower()
    return flag in {"1", "true", "yes"}


def is_ego_lite_supported(platform_name: str | None = None) -> bool:
    if _is_ego_explicitly_disabled():
        return False
    return is_supported_os(platform_name)


def get_browser_backend(platform_name: str | None = None) -> str:
    if _is_ego_explicitly_disabled():
        return "disabled"
    return "ego_lite" if is_supported_os(platform_name) else "disabled"


def is_browser_agent_supported(platform_name: str | None = None) -> bool:
    return get_browser_backend(platform_name) != "disabled"


def get_ego_unsupported_reason(platform_name: str | None = None) -> str | None:
    if _is_ego_explicitly_disabled():
        return "Browser automation dinonaktifkan oleh XIAODESK_DISABLE_EGO."
    if not is_supported_os(platform_name):
        return UNSUPPORTED_OS_MSG
    return None


def find_ego_binary(platform_name: str | None = None) -> str | None:
    os_name = get_os_name(platform_name)
    if os_name not in SUPPORTED_PLATFORMS:
        return None
    ego_bin = shutil.which("ego-browser")
    if ego_bin:
        return ego_bin
    if os_name == "windows":
        cand = Path.home() / ".local" / "share" / "ego" / "active_version_dir" / "ego-browser.exe"
        if cand.is_file():
            return str(cand)
    elif os_name == "macos":
        for cand in (
            Path.home() / ".local" / "share" / "ego" / "active_version_dir" / "ego-browser",
            Path("/Applications/Ego.app/Contents/MacOS/ego-browser"),
        ):
            if cand.is_file():
                return str(cand)
    return None


def find_ego_gui_binary(platform_name: str | None = None) -> str | None:
    """Locate the Ego Lite desktop browser executable (separate from ego-browser CLI)."""
    os_name = get_os_name(platform_name)
    if os_name not in SUPPORTED_PLATFORMS:
        return None
    if os_name == "windows":
        candidates: list[Path] = []
        for env_key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(env_key, "")
            if base:
                candidates.append(Path(base) / "Citro Labs" / "ego lite" / "Application" / "ego.exe")
                candidates.append(Path(base) / "Programs" / "ego lite" / "ego.exe")
        candidates.append(Path(r"C:\Program Files\Citro Labs\ego lite\Application\ego.exe"))
        for cand in candidates:
            if cand.is_file():
                return str(cand)
        return None
    if os_name == "macos":
        for cand in (
            Path("/Applications/Ego Lite.app"),
            Path("/Applications/Ego.app"),
            Path.home() / "Applications" / "Ego Lite.app",
            Path.home() / "Applications" / "Ego.app",
        ):
            if cand.exists():
                return str(cand)
    return None


def get_platform_summary() -> dict[str, Any]:
    os_name = get_os_name()
    ego_bin = find_ego_binary()
    supported = is_supported_os()
    return {
        "os": os_name,
        "supported_os": supported,
        "supported_platforms": list(SUPPORTED_PLATFORMS),
        "platform_detail": platform.platform(),
        "python_version": platform.python_version(),
        "browser_backend": get_browser_backend(),
        "ego_binary_found": bool(ego_bin),
        "ego_binary_path": ego_bin,
        "ego_install_advice": EGO_INSTALL_ADVICE if (is_ego_lite_supported() and not ego_bin) else None,
        "node_available": bool(shutil.which("node")),
        "osascript_available": bool(shutil.which("osascript")) if os_name == "macos" else None,
    }
