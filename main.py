"""XiaoDesk: Ultra-lean MCP bridge allowing Xiaozhi ESP32 to control this PC."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

# Ensure UTF-8 streams on Windows consoles, pythonw.exe (where stdio is None), and stdio JSON-RPC framing.
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
for _stream_name in ("stdin", "stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream is None and _stream_name in ("stdout", "stderr"):
        try:
            setattr(sys, _stream_name, open(os.devnull, "w", encoding="utf-8"))
        except Exception:
            pass
    elif _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from src.constants.system import SystemConstants
from src.logging import get_logger, setup_logging
from src.mcp.mcp_server import McpServer
from src.utils.mcp_config import (
    clear_saved_mcp_endpoint,
    detect_endpoint_source,
    load_config,
)
from src.utils.platform_support import (
    UNSUPPORTED_OS_MSG,
    get_platform_summary,
    is_supported_os,
)
from src.utils.resource_finder import get_project_root
from src.utils.user_hub import (
    copy_text_to_clipboard,
    ensure_user_hub,
    open_in_file_manager,
    scan_output_files,
)

logger = get_logger("main")

_DELETE_ALIASES = frozenset(
    {"delete", "delete-mcp", "clear-mcp", "remove-mcp", "hapus-mcp", "reset-mcp"}
)
_KNOWN_COMMANDS = (
    "start",
    "worker",
    "delete",
    "delete-mcp",
    "clear-mcp",
    "remove-mcp",
    "hapus-mcp",
    "reset-mcp",
    "update",
    "status",
    "gui",
    "app",
    "open",
    "logs",
    "history",
    "web",
    "doctor",
    "list-tools",
    "stdio",
    "tool",
)


def _load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def resolve_endpoint(cli_endpoint: str | None, config: dict[str, Any]) -> str:
    endpoint, _ = detect_endpoint_source(cli_endpoint, config)
    return endpoint


def _check_dependency(module_name: str) -> bool:
    try:
        __import__(module_name)
        return True
    except Exception:
        return False


def print_doctor(server: McpServer, endpoint: str) -> int:
    from src.bridge.ws_bridge import mask_endpoint_url

    summary = get_platform_summary()
    deps = {
        "websockets": _check_dependency("websockets"),
        "psutil": _check_dependency("psutil"),
        "pyperclip": _check_dependency("pyperclip"),
        "pynput": _check_dependency("pynput"),
        "comtypes (win32)": _check_dependency("comtypes"),
        "pycaw (win32)": _check_dependency("pycaw"),
        "pywin32 (win32)": _check_dependency("win32gui"),
        "cli_hub (optional)": _check_dependency("cli_hub"),
    }
    report = {
        "app": SystemConstants.APP_DISPLAY_NAME,
        "version": SystemConstants.APP_VERSION,
        "platform": summary,
        "endpoint_configured": bool(endpoint),
        "endpoint_preview": mask_endpoint_url(endpoint) if endpoint else "(not set)",
        "dependencies": deps,
        "enabled_namespaces": sorted(server.namespace_counts().keys()),
        "tool_counts": server.namespace_counts(),
        "total_tools": len(server.tools),
        "tools_list_payload_bytes": server.tools_list_payload_bytes(),
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    core_missing = [
        k for k in ("websockets", "psutil", "pyperclip", "pynput") if not deps[k]
    ]
    if sys.platform == "win32":
        core_missing += [
            k for k in ("comtypes (win32)", "pycaw (win32)", "pywin32 (win32)") if not deps[k]
        ]
    return 1 if core_missing else 0


def print_tools(server: McpServer) -> int:
    print(f"{SystemConstants.APP_DISPLAY_NAME} v{SystemConstants.APP_VERSION}")
    print(f"Total active tools: {len(server.tools)}")
    print(f"tools/list JSON size: {server.tools_list_payload_bytes():,} bytes\n")
    for tool in server.tools:
        print(f"  - {tool.name}")
    return 0


def print_status(server: McpServer, endpoint: str, source: str, config_path: Path, config: dict[str, Any]) -> int:
    from src.bridge.ws_bridge import mask_endpoint_url

    hub = ensure_user_hub(config)
    print(f"{SystemConstants.APP_DISPLAY_NAME} v{SystemConstants.APP_VERSION}")
    print(f"Config      : {config_path}")
    print(f"Rumah Data  : {hub['home']}")
    print(f"  - Output  : {hub['output']}")
    print(f"  - Riwayat : {hub['vault']}")
    print(f"  - Log     : {hub['logs']}")
    print(f"MCP Status  : {'TERSIMPAN' if endpoint else 'BELUM DIISI'}")
    if endpoint:
        print(f"Endpoint    : {mask_endpoint_url(endpoint)} (sumber: {source})")
        print("Mode start  : Langsung jalan di terminal (tanpa GUI)")
    else:
        print("Mode start  : Akan membuka GUI untuk memasukkan MCP Endpoint")
    print(f"Tool aktif  : {len(server.tools)} tool ({len(server.namespace_counts())} namespace)")
    from src.desktop_app.worker import get_worker_status, resolve_worker_data_dir

    ws = get_worker_status(resolve_worker_data_dir(config))
    if ws.get("running"):
        mcp_st = (ws.get("mcp_bridge") or {}).get("state", "?")
        wa_st = (ws.get("wa") or {}).get("status", "?")
        print(f"Worker      : AKTIF (PID {ws.get('pid')}, uptime {ws.get('uptime_sec', 0)}s)")
        print(f"  - URL     : {ws.get('url', '')}")
        print(f"  - MCP     : {mcp_st} ({ws.get('total_tools', len(server.tools))} tools)")
        print(f"  - WA      : {wa_st}")
    else:
        print("Worker      : BELUM AKTIF (otomatis menyala saat membuka XiaoDesk Desktop / 'xiaodesk worker start')")
    print("\nPerintah cepat:")
    print("  xiaodesk app         - Buka Aplikasi Desktop Studio (otomatis attach ke Worker)")
    print("  xiaodesk worker      - Kelola Worker latar belakang (start|stop|status|restart)")
    print("  xiaodesk start       - Nyalakan Worker latar belakang (atau --headless untuk terminal langsung)")
    print("  xiaodesk web         - Buka Dashboard Web lokal (Output, Riwayat, Log & Salin)")
    print("  xiaodesk open        - Buka folder Documents\\XiaoDesk (output|vault|logs)")
    print("  xiaodesk logs        - Lihat log terbaru (tambah --copy untuk salin)")
    print("  xiaodesk history     - Lihat ringkasan riwayat & file buatan (--copy untuk salin)")
    print("  xiaodesk delete      - Hapus MCP Endpoint tersimpan")
    print("  xiaodesk update      - Update kode & dependensi Python")
    print("  xiaodesk gui         - Paksa buka GUI")
    print("  xiaodesk status      - Cek status konfigurasi")
    print("  xiaodesk doctor      - Cek dependensi & Ego Lite")
    print("  xiaodesk list-tools  - Lihat daftar semua tool aktif")
    return 0


def run_open_command(config: dict[str, Any], target: str = "home") -> int:
    hub = ensure_user_hub(config)
    mapping = {
        "": hub["home"],
        "home": hub["home"],
        "data": hub["home"],
        "output": hub["output"],
        "files": hub["output"],
        "vault": hub["vault"],
        "riwayat": hub["vault"],
        "notes": hub["vault"],
        "log": hub["logs"],
        "logs": hub["logs"],
    }
    key = (target or "home").strip().lower()
    folder = mapping.get(key)
    if folder is None:
        print(f"[ERROR] Target folder '{target}' tidak dikenal. Pilih: home | output | vault | logs")
        return 2
    ok = open_in_file_manager(folder)
    if ok:
        print(f"[OK] Membuka folder: {folder}")
        return 0
    print(f"[INFO] Folder tersedia di: {folder}")
    return 1


def format_logs_text(config: dict[str, Any], *, limit: int = 40, failed_only: bool = False) -> str:
    from src.mcp.tools.memory.service import redact_secrets

    hub = ensure_user_hub(config)
    log_file = hub["logs"] / "tool_calls.jsonl"
    if not log_file.is_file():
        return ""
    raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    rows: list[str] = []
    for raw in raw_lines:
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        status = str(obj.get("status") or "").lower()
        if failed_only and status == "success":
            continue
        ts = obj.get("ts", "")
        tool = obj.get("tool", "")
        ms = obj.get("duration_ms", 0)
        summary = redact_secrets(str(obj.get("summary") or ""))
        error = redact_secrets(str(obj.get("error") or ""))
        extra = f" | {summary}" if summary else ""
        if error:
            extra += f" | ERR: {error}"
        rows.append(f"[{ts}] [{status.upper()}] {tool} ({ms} ms){extra}")
    return "\n".join(rows[-max(1, min(int(limit or 40), 500)) :])


def run_logs_command(config: dict[str, Any], *, limit: int = 40, copy: bool = False, failed_only: bool = False) -> int:
    text = format_logs_text(config, limit=limit, failed_only=failed_only)
    if not text:
        print("[INFO] Belum ada log aktivitas.")
        return 0
    print(text)
    if copy:
        ok = copy_text_to_clipboard(text)
        print("\n[OK] Log sudah disalin ke clipboard (token & password disamarkan)." if ok else "\n[WARN] Gagal menyalin ke clipboard.")
    return 0


def run_history_command(config: dict[str, Any], *, copy: bool = False) -> int:
    hub = ensure_user_hub(config)
    lines: list[str] = [
        f"Rumah Data : {hub['home']}",
        f"Output     : {hub['output']}",
        f"Riwayat    : {hub['vault']}",
        "",
    ]
    index_file = hub["vault"] / "_INDEX.md"
    if index_file.is_file():
        lines.append(index_file.read_text(encoding="utf-8", errors="replace").strip())
    files = scan_output_files(hub["output"], limit=10)
    lines.append("\n## File Buatan Terbaru")
    if files:
        for f in files:
            lines.append(f"- [{f['category']}] {f['name']} ({f['modified_at']}) -> {f['full_path']}")
    else:
        lines.append("- (belum ada file di folder Output)")
    text = "\n".join(lines)
    print(text)
    if copy:
        ok = copy_text_to_clipboard(text)
        print("\n[OK] Ringkasan riwayat disalin ke clipboard." if ok else "\n[WARN] Gagal menyalin ke clipboard.")
    return 0


def run_delete_mcp(config_path: Path, config: dict[str, Any], env_path: Path) -> int:
    from src.desktop_app.worker import get_live_worker, resolve_worker_data_dir, worker_api_call

    live = get_live_worker(resolve_worker_data_dir(config))
    same_cfg = False
    if live is not None and live.get("config_path"):
        try:
            same_cfg = Path(str(live["config_path"])).resolve() == Path(config_path).resolve()
        except Exception:
            same_cfg = False
    if live is not None and same_cfg:
        try:
            worker_api_call(live, "POST", "/api/settings/delete-mcp", {"confirm": True}, timeout=5.0)
            print(f"[OK] MCP Endpoint di Worker aktif (PID {live.get('pid')}) ikut dihentikan & disinkronkan.")
        except Exception:
            pass
    cleared = clear_saved_mcp_endpoint(config_path, config, env_path=env_path)
    if cleared:
        print(f"[OK] MCP Endpoint berhasil dihapus dari: {', '.join(cleared)}")
    else:
        print("[INFO] Tidak ada MCP Endpoint tersimpan yang perlu dihapus.")
    print("Buka 'XiaoDesk Desktop' atau jalankan 'xiaodesk start' untuk memasukkan MCP baru.")
    return 0


def run_worker_command(config_path: Path, config: dict[str, Any], action: str = "start") -> int:
    from src.desktop_app.worker import (
        ensure_worker_running,
        get_worker_status,
        resolve_worker_data_dir,
        run_worker_daemon,
        stop_worker,
    )

    act = (action or "start").strip().lower()
    data_dir = resolve_worker_data_dir(config)
    if act == "run":
        return run_worker_daemon(config_path, config=config)
    if act == "status":
        st = get_worker_status(data_dir)
        print(json.dumps(st, indent=2, ensure_ascii=False))
        return 0 if st.get("running") else 1
    if act == "stop":
        ok, msg = stop_worker(data_dir)
        print(f"[{'OK' if ok else 'INFO'}] {msg}")
        return 0
    if act == "restart":
        stop_worker(data_dir)
        info = ensure_worker_running(config_path, config)
        st = get_worker_status(data_dir)
        print(f"[OK] Worker di-restart (PID {info.get('pid')}) -> {info.get('url')}")
        print(f"     MCP: {(st.get('mcp_bridge') or {}).get('state', '?')} | WA: {(st.get('wa') or {}).get('status', '?')} | Tools: {st.get('total_tools', '?')}")
        return 0
    if act == "start":
        info = ensure_worker_running(config_path, config)
        st = get_worker_status(data_dir)
        print(f"[OK] XiaoDesk Worker aktif di latar belakang (PID {info.get('pid')})")
        print(f"     URL : {info.get('url')}")
        print(f"     MCP : {(st.get('mcp_bridge') or {}).get('state', '?')} | WA: {(st.get('wa') or {}).get('status', '?')} | Tools: {st.get('total_tools', '?')}")
        print("     Tip : Jendela XiaoDesk Desktop & Terminal kini berbagi Worker yang sama tanpa saling mematikan.")
        return 0
    print(f"[ERROR] Aksi worker '{action}' tidak dikenal. Pilih: start | stop | status | restart")
    return 2


def run_update(root: Path, *, upgrade_deps: bool = True) -> int:
    print(f"=== Update {SystemConstants.APP_DISPLAY_NAME} ===")
    print(f"Folder : {root}")
    print(f"Python : {sys.executable}")

    if (root / ".git").exists():
        print("\n[1/2] Memeriksa pembaruan kode (git pull --ff-only)...")
        rc = subprocess.call(["git", "pull", "--ff-only"], cwd=str(root))
        if rc != 0:
            print(f"[ERROR] git pull gagal (kode {rc}). Perbaiki status git lalu coba lagi.")
            return rc
    else:
        print("\n[1/2] Folder ini bukan repo git — langkah git pull dilewati.")

    req_file = root / "requirements.txt"
    if upgrade_deps and req_file.is_file():
        print("\n[2/2] Memperbarui dependensi Python dari requirements.txt...")
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "-r", str(req_file)]
        rc = subprocess.call(cmd, cwd=str(root))
        if rc != 0:
            print(f"[ERROR] Pembaruan dependensi gagal (kode {rc}).")
            return rc
    else:
        print("\n[2/2] Pembaruan dependensi dilewati.")

    print("\n[SELESAI] Update berhasil.")
    print("Catatan: Untuk mengganti URL MCP Endpoint, hapus dulu dengan 'xiaodesk delete' lalu jalankan 'xiaodesk start'.")
    return 0


def _run_terminal_bridge(server: McpServer, endpoint: str, config: dict[str, Any], source: str) -> int:
    from src.bridge.ws_bridge import mask_endpoint_url, run_websocket_bridge
    from src.utils.bridge_lock import acquire_bridge_lock, release_bridge_lock

    hub = ensure_user_hub(config)
    data_dir = hub["home"] / "Data"
    acquired, holder = acquire_bridge_lock(data_dir, owner="cli")
    if not acquired:
        owner = holder.get("owner", "desktop")
        pid = holder.get("pid", "?")
        print(f"[INFO] Bridge XiaoZhi sudah aktif di '{owner}' (PID {pid}).")
        print("       Tidak perlu menjalankan dua terminal — tutup aplikasi lain dulu bila ingin pindah ke terminal.")
        return 0

    print(f"{SystemConstants.APP_DISPLAY_NAME} v{SystemConstants.APP_VERSION}")
    print(f"MCP Endpoint : {mask_endpoint_url(endpoint)} (sumber: {source})")
    print(f"Tool aktif   : {len(server.tools)} tool ({len(server.namespace_counts())} namespace)")
    print("Mode         : Terminal (tanpa GUI). Tekan Ctrl+C untuk berhenti.")
    print("Tip          : Sekarang Anda juga bisa membuka ikon 'XiaoDesk Desktop' tanpa terminal.\n")
    try:
        asyncio.run(
            run_websocket_bridge(
                server,
                endpoint,
                initial_backoff=float(config.get("reconnect_initial_seconds") or 1.0),
                max_backoff=float(config.get("reconnect_max_seconds") or 30.0),
            )
        )
    except KeyboardInterrupt:
        logger.info("Stopped by user.")
    finally:
        release_bridge_lock(data_dir)
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="XiaoDesk: Lean MCP PC-control bridge for Xiaozhi ESP32"
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=_KNOWN_COMMANDS,
        help="Perintah: app | start | web | open | logs | history | delete | update | status | gui | doctor | list-tools | stdio",
    )
    parser.add_argument(
        "target",
        nargs="?",
        default="",
        help="Sub-target opsional (mis. 'open output|vault|logs|home')",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=get_project_root() / "config.json",
        help="Path to config.json",
    )
    parser.add_argument(
        "--endpoint",
        default=None,
        help="Xiaozhi Cloud MCP WebSocket URL (wss://api.xiaozhi.me/mcp/?token=...)",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Force opening desktop GUI even if MCP endpoint is already saved",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run WebSocket MCP bridge in terminal without GUI (fail if MCP is empty)",
    )
    parser.add_argument(
        "--stdio",
        action="store_true",
        help="Run as standard stdio MCP server (for mcp_pipe.py / Claude / Antigravity / xiaozhi-esp32-server)",
    )
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="List all active MCP tools and exit",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Run environment, dependency, and endpoint diagnostics and exit",
    )
    parser.add_argument(
        "--no-deps",
        action="store_true",
        help="With 'update': skip upgrading Python dependencies",
    )
    parser.add_argument(
        "--copy",
        action="store_true",
        help="With 'logs' or 'history': copy output to clipboard",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=40,
        help="With 'logs': number of recent log lines",
    )
    parser.add_argument(
        "--failed",
        action="store_true",
        help="With 'logs': show only failed tool calls",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="With 'web': local dashboard port (127.0.0.1 only)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="With 'web': do not open browser automatically",
    )
    parser.add_argument(
        "--browser",
        action="store_true",
        help="With 'app': buka XiaoDesk Desktop Studio di tab browser lokal (tanpa jendela PyWebView)",
    )
    parser.add_argument(
        "--json",
        default="{}",
        help="With 'tool': JSON arguments for the XiaoDesk tool call (e.g. '{\"run_id\":\"...\"}')",
    )
    return parser


def run_tool_command(config: dict[str, Any], tool_name: str, json_args: str = "{}") -> int:
    """Zero-setup CLI bridge: invoke any live XiaoDesk tool via the running local Worker."""
    import urllib.error
    import urllib.request
    from src.desktop_app.worker import resolve_worker_data_dir

    name = (tool_name or "list").strip()
    state_file = resolve_worker_data_dir(config) / "worker_state.json"
    if not state_file.is_file():
        print(json.dumps({"status": "error", "message": "XiaoDesk Worker belum berjalan. Buka XiaoDesk Desktop terlebih dahulu."}, ensure_ascii=False))
        return 1
    try:
        st = json.loads(state_file.read_text(encoding="utf-8"))
        port = int(st.get("port") or 0)
        token = str(st.get("token") or "")
    except Exception as exc:
        print(json.dumps({"status": "error", "message": f"Gagal membaca worker_state.json: {exc}"}, ensure_ascii=False))
        return 1
    if not port or not token:
        print(json.dumps({"status": "error", "message": "Data worker tidak valid."}, ensure_ascii=False))
        return 1

    base = f"http://127.0.0.1:{port}"
    headers = {"X-XiaoDesk-Token": token, "Content-Type": "application/json"}
    try:
        if name.lower() in ("list", "ls", "tools"):
            req = urllib.request.Request(f"{base}/api/tools/list", headers=headers, method="GET")
        else:
            raw_json = (json_args or "{}").strip()
            try:
                args_dict = json.loads(raw_json) if raw_json else {}
            except Exception as exc:
                print(json.dumps({"status": "error", "message": f"Argumen --json tidak valid: {exc}"}, ensure_ascii=False))
                return 2
            if not isinstance(args_dict, dict):
                print(json.dumps({"status": "error", "message": "Argumen --json harus berupa objek JSON {}."}, ensure_ascii=False))
                return 2
            payload = json.dumps({"name": name, "arguments": args_dict}).encode("utf-8")
            req = urllib.request.Request(f"{base}/api/tools/call", data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            print(resp.read().decode("utf-8", errors="replace"))
        return 0
    except urllib.error.HTTPError as he:
        err_body = he.read().decode("utf-8", errors="replace")
        print(err_body or json.dumps({"status": "error", "http_status": he.code}, ensure_ascii=False))
        return 1
    except Exception as exc:
        print(json.dumps({"status": "error", "message": f"Gagal menghubungi XiaoDesk Worker: {exc}"}, ensure_ascii=False))
        return 1


def main(argv: list[str] | None = None) -> int:
    root = get_project_root()
    env_path = root / ".env"
    _load_dotenv(env_path)
    args = build_arg_parser().parse_args(argv)
    cmd = (args.command or "").strip().lower()

    if cmd in _DELETE_ALIASES:
        config = load_config(args.config)
        return run_delete_mcp(args.config, config, env_path)

    if cmd == "update":
        if not is_supported_os():
            print(f"[ERROR] {UNSUPPORTED_OS_MSG}")
            return 2
        return run_update(root, upgrade_deps=not args.no_deps)

    config = load_config(args.config)
    if not config and args.config == get_project_root() / "config.json":
        example_cfg = get_project_root() / "config.example.json"
        if example_cfg.is_file():
            config = load_config(example_cfg)
    setup_logging(str(config.get("log_level") or "INFO"))

    if not is_supported_os() and cmd in ("worker", "app"):
        logger.error("%s", UNSUPPORTED_OS_MSG)
        return 2

    if cmd == "worker":
        return run_worker_command(args.config, config, args.target or "start")

    if cmd == "tool":
        return run_tool_command(config, args.target or "list", args.json)

    if cmd == "app":
        from src.desktop_app.app_shell import launch_desktop_app

        return launch_desktop_app(args.config, config=config, browser_only=bool(args.browser))

    server = McpServer(config=config)
    server.register_tools()
    endpoint, source = detect_endpoint_source(args.endpoint, config, env_path=env_path)

    if args.list_tools or cmd == "list-tools":
        return print_tools(server)
    if args.doctor or cmd == "doctor":
        return print_doctor(server, endpoint)
    if cmd == "status":
        return print_status(server, endpoint, source, args.config, config)

    if not is_supported_os():
        logger.error("%s", UNSUPPORTED_OS_MSG)
        return 2
    if cmd == "open":
        return run_open_command(config, args.target or "home")
    if cmd == "logs":
        return run_logs_command(config, limit=args.limit, copy=args.copy, failed_only=args.failed)
    if cmd == "history":
        return run_history_command(config, copy=args.copy)
    if cmd == "web":
        from src.ui.web_dashboard import run_dashboard_blocking

        return run_dashboard_blocking(config, port=args.port, open_browser=not args.no_browser)

    if args.stdio or cmd == "stdio":
        from src.bridge.stdio_bridge import run_stdio_bridge

        try:
            asyncio.run(run_stdio_bridge(server))
        except KeyboardInterrupt:
            pass
        return 0

    if args.headless:
        if not endpoint:
            logger.error(
                "Xiaozhi MCP endpoint belum diisi! "
                "Jalankan 'xiaodesk start' untuk membuka GUI, "
                "isi config.json ('mcp_endpoint'), file .env (XIAOZHI_MCP_ENDPOINT=...), "
                "atau jalankan dengan --endpoint URL."
            )
            return 2
        return _run_terminal_bridge(server, endpoint, config, source)

    # Smart start behavior:
    # - Force GUI when explicitly requested (--gui or 'gui' subcommand).
    # - Otherwise, if MCP endpoint is already configured, ensure the shared Background Worker is running
    #   (never spawns a competing duplicate MCP/WA bridge alongside XiaoDesk Desktop!).
    # - If MCP endpoint is empty, launch GUI so user can paste & verify it.
    if not args.gui and cmd != "gui" and endpoint:
        return run_worker_command(args.config, config, "start")

    if not endpoint:
        logger.info("Belum ada MCP Endpoint tersimpan — membuka GUI...")

    from src.ui.gui_app import launch_gui

    return launch_gui(
        config_path=args.config,
        config=config,
        server=server,
        initial_endpoint=endpoint,
    )


if __name__ == "__main__":
    raise SystemExit(main())
