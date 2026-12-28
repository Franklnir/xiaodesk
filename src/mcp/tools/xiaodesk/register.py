"""MCP tools allowing Xiaozhi to explain XiaoDesk commands, check status, and open safe UI panels."""

from __future__ import annotations

import json
import subprocess
import sys
import webbrowser
from collections.abc import Callable
from typing import Any

from src.constants.system import SystemConstants
from src.logging import get_logger
from src.mcp.tooling import McpTool, Property, PropertyList, PropertyType
from src.ui.web_dashboard import DashboardHandle
from src.utils.platform_support import find_ego_binary, get_os_name, is_supported_os
from src.utils.resource_finder import get_project_root
from src.utils.user_hub import ensure_user_hub, open_in_file_manager

logger = get_logger()

_COMMANDS_GUIDE: list[dict[str, str]] = [
    {"command": "xiaodesk start", "desc": "Smart start: buka GUI jika MCP belum ada, atau langsung jalan di terminal jika MCP sudah tersimpan."},
    {"command": "xiaodesk web", "desc": "Buka Dashboard Web lokal (127.0.0.1) untuk melihat File Buatan, Riwayat, Kebiasaan, dan Salin Log."},
    {"command": "xiaodesk open", "desc": "Buka folder utama Documents/XiaoDesk (sub-target: output | vault | logs)."},
    {"command": "xiaodesk logs --copy", "desc": "Tampilkan & salin log aktivitas terbaru (token/password otomatis disamarkan)."},
    {"command": "xiaodesk logs --failed", "desc": "Tampilkan hanya panggilan tool yang gagal."},
    {"command": "xiaodesk history --copy", "desc": "Tampilkan & salin ringkasan riwayat + daftar file buatan terbaru."},
    {"command": "xiaodesk gui", "desc": "Buka jendela GUI (pengaturan tool, status koneksi, tombol Dashboard, Buka Folder, Salin Log)."},
    {"command": "xiaodesk status", "desc": "Cek status MCP tersimpan (token disamarkan), lokasi folder data, & jumlah tool aktif."},
    {"command": "xiaodesk doctor", "desc": "Cek dependensi Python, Ego Lite, dan kesiapan OS (Windows/macOS)."},
    {"command": "xiaodesk list-tools", "desc": "Tampilkan daftar semua tool MCP aktif."},
    {"command": "xiaodesk update", "desc": "Update kode (git pull) & dependensi Python (tidak menghapus MCP)."},
    {"command": "xiaodesk delete", "desc": "KHUSUS PENGGUNA: hapus MCP Endpoint tersimpan agar 'xiaodesk start' membuka GUI lagi. AI dilarang menjalankannya."},
]


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def register_xiaodesk_tools(
    add_tool: Callable[[McpTool], None],
    *,
    config: dict[str, Any],
    server: Any,
    dashboard_handle: DashboardHandle | None = None,
) -> DashboardHandle:
    """Register safe xiaodesk.* self-help, status, and UI-opener tools (intentionally NO delete tool)."""
    dash = dashboard_handle if dashboard_handle is not None else DashboardHandle(config)

    async def _help(_args: dict[str, Any]) -> str:
        hub = ensure_user_hub(config)
        return _dump(
            {
                "status": "success",
                "app": SystemConstants.APP_DISPLAY_NAME,
                "version": SystemConstants.APP_VERSION,
                "commands": _COMMANDS_GUIDE,
                "quick_answers": {
                    "buka_web_dashboard": "Ketik 'xiaodesk web' di terminal atau panggil xiaodesk.open_panel(target='web').",
                    "buka_settingan_gui": "Ketik 'xiaodesk gui' di terminal atau panggil xiaodesk.open_panel(target='gui').",
                    "buka_folder_file": "Ketik 'xiaodesk open output' atau panggil xiaodesk.open_panel(target='output').",
                    "buka_riwayat_obsidian": "Buka Documents/XiaoDesk/Riwayat di Obsidian, atau ketik 'xiaodesk open vault'.",
                    "salin_log": "Ketik 'xiaodesk logs --copy' atau klik tombol 'Salin Log' di GUI / Dashboard Web.",
                    "hapus_mcp": "Harus dilakukan sendiri oleh pengguna via 'xiaodesk delete' di terminal atau tombol 'Hapus MCP' di GUI.",
                },
                "data_paths": {k: str(v) for k, v in hub.items()},
                "safety_rule": (
                    "DILARANG menjalankan 'xiaodesk delete' atau mengubah/menghapus config.json/.env XiaoDesk secara otomatis. "
                    "Jika pengguna memintanya, jelaskan caranya dan minta pengguna melakukannya sendiri."
                ),
            }
        )

    async def _status(_args: dict[str, Any]) -> str:
        from src.bridge.ws_bridge import mask_endpoint_url
        from src.utils.mcp_config import detect_endpoint_source

        hub = ensure_user_hub(config)
        env_path = get_project_root() / ".env"
        endpoint, source = detect_endpoint_source(None, config, env_path=env_path)
        ego_bin = find_ego_binary()
        return _dump(
            {
                "status": "success",
                "app": SystemConstants.APP_DISPLAY_NAME,
                "version": SystemConstants.APP_VERSION,
                "os": get_os_name(),
                "supported_os": is_supported_os(),
                "endpoint_configured": bool(endpoint),
                "endpoint_preview": mask_endpoint_url(endpoint) if endpoint else "(belum diisi)",
                "endpoint_source": source or "(none)",
                "active_tools": len(server.tools),
                "namespaces": server.namespace_counts(),
                "ego_lite_found": bool(ego_bin),
                "dashboard_url": dash.url or None,
                "data_paths": {k: str(v) for k, v in hub.items()},
                "note": "Untuk menghapus/mengganti MCP, pengguna harus menjalankan 'xiaodesk delete' sendiri atau klik 'Hapus MCP' di GUI.",
            }
        )

    async def _open_panel(args: dict[str, Any]) -> str:
        target = str(args.get("target") or "").strip().lower()
        if target in ("delete", "delete-mcp", "clear-mcp", "remove-mcp", "hapus-mcp", "reset-mcp"):
            return _dump(
                {
                    "status": "error",
                    "message": (
                        "Ditolak demi keamanan: AI dilarang menghapus MCP Endpoint. "
                        "Minta pengguna menjalankan 'xiaodesk delete' sendiri di terminal atau menekan tombol 'Hapus MCP' di GUI."
                    ),
                }
            )

        hub = ensure_user_hub(config)
        if target == "web":
            url = dash.ensure_started()
            webbrowser.open(url)
            return _dump(
                {
                    "status": "success",
                    "target": "web",
                    "url": url,
                    "message": f"Dashboard lokal XiaoDesk dibuka di {url} (juga bisa dibuka manual lewat perintah 'xiaodesk web').",
                }
            )

        if target == "gui":
            main_py = get_project_root() / "main.py"
            subprocess.Popen(
                [sys.executable, str(main_py), "gui"],
                cwd=str(get_project_root()),
                start_new_session=(sys.platform != "win32"),
            )
            return _dump(
                {
                    "status": "success",
                    "target": "gui",
                    "message": "Jendela GUI XiaoDesk sedang dibuka (juga bisa dibuka manual lewat 'xiaodesk gui').",
                }
            )

        folder_map = {
            "home": hub["home"],
            "output": hub["output"],
            "files": hub["output"],
            "vault": hub["vault"],
            "riwayat": hub["vault"],
            "log": hub["logs"],
            "logs": hub["logs"],
        }
        folder = folder_map.get(target)
        if folder is None:
            return _dump(
                {
                    "status": "error",
                    "message": "Target tidak valid. Pilih: web | gui | home | output | vault | logs.",
                }
            )

        ok = open_in_file_manager(folder)
        return _dump(
            {
                "status": "success" if ok else "error",
                "target": target,
                "path": str(folder),
                "message": (
                    f"Folder dibuka: {folder}"
                    if ok
                    else f"Tidak dapat membuka folder secara otomatis: {folder}"
                ),
            }
        )

    tools = [
        McpTool(
            "xiaodesk.help",
            "Read all XiaoDesk terminal commands (start, web, open, logs, history, gui, status, doctor, update) and how to answer user questions like 'how do I open settings/dashboard/logs?'. NOTE: 'xiaodesk delete' is strictly user-only.",
            PropertyList(),
            _help,
        ),
        McpTool(
            "xiaodesk.status",
            "Read-only check of XiaoDesk configuration status: masked MCP endpoint status, active tools/namespaces, Ego Lite readiness, and Documents/XiaoDesk folder paths.",
            PropertyList(),
            _status,
        ),
        McpTool(
            "xiaodesk.open_panel",
            "Open a safe XiaoDesk UI/folder for the user without touching the terminal. target: web (local dashboard) | gui (settings window) | home | output | vault | logs. Never deletes MCP or config.",
            PropertyList([Property("target", PropertyType.STRING)]),
            _open_panel,
        ),
    ]

    for tool in tools:
        add_tool(tool)
    logger.info("Registered %d XiaoDesk self-help MCP tools (xiaodesk.*)", len(tools))
    return dash
