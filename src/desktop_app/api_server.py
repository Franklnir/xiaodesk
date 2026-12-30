"""Local 127.0.0.1 HTTP JSON API server powering XiaoDesk Desktop App (with CSRF token & req_id tracing)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from src.constants.system import SystemConstants
from src.desktop_app.database import XiaoDeskDatabase
from src.desktop_app.doc_skills import SUPPORTED_SKILLS, generate_document, skill_category
from src.desktop_app.mcp_bridge_controller import EmbeddedMcpBridge
from src.desktop_app.office_cli import find_officecli_binary
from src.desktop_app.monitor import (
    clean_preview_screenshots,
    collect_runtime_metrics,
    collect_storage_report,
)
from src.desktop_app.security import (
    constant_time_equal,
    get_windows_autostart,
    mask_secret_preview,
    new_id,
    new_session_token,
    resolve_whitelisted_path,
    set_windows_autostart,
)
from src.desktop_app.updater import apply_update, check_for_update
from src.desktop_app.recording_service import RecordingService
from src.desktop_app.wa_client import WaBridgeClient
from src.desktop_app.workflow_engine import WorkflowRunner
from src.mcp.mcp_server import ALL_NAMESPACES, McpServer
from src.mcp.tools.ego.service import EgoBrowserService
from src.utils.mcp_config import clear_saved_mcp_endpoint, load_config, save_config
from src.utils.platform_support import EGO_DOWNLOAD_URL, find_ego_binary, find_ego_gui_binary
from src.utils.resource_finder import get_project_root
from src.utils.user_hub import ensure_user_hub, open_in_file_manager

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}

_XIAOZHI_PROMPT_TEMPLATE = (
    "Di awal tugas atau saat sesi baru tersambung / setelah timeout, WAJIB panggil memory.get_recent dulu agar tahu tanggal/waktu, konteks terakhir, kebiasaan user, dan pola gagal. Jika 'pending_automations' ada sesi yang belum selesai, WAJIB tanyakan ke user: 'Apakah kamu yakin ingin melanjutkan sesi terakhir (...)?' dan panggil automation.resume jika user setuju (jangan diam-diam mengulang dari awal bila sudah ada progres!).\n"
    "Sebelum membuka situs atau aplikasi yang disebut user, cek skills.find jika ragu.\n"
    "Jika suatu cara gagal, jangan ulangi pola yang sama; gunakan alternatif (mis. ego.inspect_dom untuk tombol kecil di browser) — dan panggil automation.retry jika ingin mengulang node yang gagal (self-heal).\n"
    "Setelah tugas penting selesai, simpan ringkasan & langkah lanjut lewat memory.save_note (folder='sessions'), dan simpan SOP/hasil/kesalahan lewat skills.save.\n"
    "Sebelum & saat menjalankan automation ('jalankan automation 1'), panggil automation.list / automation.run dan WAJIB baca penuh 'prompt' serta 'config' (URL, profil Google, space, skill, path) tiap node agar benar-benar paham tujuan user.\n"
    "ORKESTRATOR WAJIB DIPATUHI: automation.run bisa berhenti dengan 'phase'. Jika phase='needs_ai_plan' → PAHAMI DULU node itu lalu WAJIB panggil automation.plan_node(run_id=..., nd_id=..., goal=..., checklist=..., done_when=...). Setelah phase='needs_ai_action' → kerjakan checklist di `space` yang diatur node memakai tangan pintar ego.* (ego.read_text, ego.extract, ego.click, ego.wait_for, ego.upload_file, ego.download, ego.tabs, ego.state, ego.dialog; ego.snapshot/inspect_dom/act bila perlu). JANGAN bikin space baru; bila space lama sempat tertutup, buka lagi dengan nama space yang sama (`strict_space=true`) agar pekerjaan berlanjut rapi.\n"
    "Untuk membaca & merangkum dokumen lokal (PDF per halaman/bab/cover, PPTX per slide, DOCX per bab, XLSX per sheet), WAJIB pakai dev.read_document(path=..., mode='outline'|'content'|'search') daripada menulis script sementara. Untuk membuat/mengedit dokumen Word/Excel/PowerPoint profesional (tabel, rumus Excel, layout slide, validasi issues), gunakan dev.office_cli.\n"
    "Verifikasi hasil nyata tiap node lewat automation.confirm_node(run_id=..., nd_id=..., verified=true, extracted_data=<hasil nyata>, note=...). Bila verified=true, engine OTOMATIS melanjutkan node berikutnya sampai phase='waiting_wa_report' atau selesai. Secara default berjalan step-by-step; hanya lompat node (mis. Node 1 langsung ke Node 3 atau WhatsApp) lewat automation.jump_node(run_id=..., to_node=..., confirmed_by_user=true) JIKA user memerintahkan atau setelah kamu tawarkan dan user setuju!\n"
    "Jika node gagal, timeout, redirect ke halaman LOGIN, CAPTCHA, atau isinya kosong, DILARANG diam dan DILARANG mengirim halaman login/mentahan ke WhatsApp! Bila halaman terhalang popup iklan, cookie banner, dialog JS, atau notifikasi bawaan browser, panggil ego.dismiss_notifications(space=..., page_label=...). Cek sesi dengan ego.session_check(space=..., page_label=...); bila perlu login, panggil ego.secure_login(nd_id=..., url=..., account='label/email', space=..., page_label=...) atau ego.google_login(...) yang otomatis memilih akun Google & mengisi password tersembunyi DPAPI dari Pengaturan Node secara aman (TANPA menampilkan password). Jika muncul OTP/2FA/CAPTCHA atau password salah → minta user menyelesaikan/mengubah di jendela Ego Lite / Pengaturan Node, lalu automation.retry.\n"
    "Untuk menyinkronkan/mengimpor akun Google Chrome/Edge ke Ego Lite atau mengecek progresnya, gunakan ego.sync_accounts(mode='refresh'|'import_all'|'status'). Sebelum login ke suatu situs atau saat user menyebut akun Google tertentu, panggil ego.account_for(target=...) / ego.accounts dulu, lalu buka situs dengan ego.open(url=..., account='label atau email') sambil tetap mematuhi `space` node bila sudah ditentukan.\n"
    "WhatsApp 'Makanan Siap Saji': DILARANG mengirim bahan mentah/snapshot/kalimat prompt! Saat phase='waiting_wa_report', susun laporan super rapi siap baca (poin-poin jelas, *tebal* satu bintang, sertakan file_id PDF/DOCX/XLSX bila ada lampiran) lalu kirim lewat automation.send_wa(message=..., title=..., file_id=..., run_id=...). DILARANG membuat, mengubah, atau menghapus node automation.\n"
    "Jika user bertanya cara buka dashboard/log/settingan, panggil xiaodesk.help atau xiaodesk.open_panel; JANGAN pernah menjalankan xiaodesk delete atau mengubah config.json/.env."
)


class DesktopAppState:
    """Shared backend container wired cleanly to existing XiaoDesk config, hub, and MCP server."""

    def __init__(self, config_path: Path, config: dict[str, Any] | None = None, *, auto_start_bridge: bool = False) -> None:
        self.config_path = Path(config_path).resolve()
        self.config = dict(config) if config is not None else load_config(self.config_path)
        self.hub = ensure_user_hub(self.config)
        self.data_dir = self.hub["home"] / "Data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = XiaoDeskDatabase(self.data_dir / "xiaodesk.db")
        self.db.sync_output_dir(self.hub["output"])
        self.db.sync_cli_tool_logs(self.hub["logs"])
        self.ego = EgoBrowserService(
            output_dir=self.hub["output"],
            node_credential_resolver=self.db.resolve_node_credential,
        )
        self.wa = WaBridgeClient(auth_dir=self.data_dir / "wa_auth", db=self.db)
        self.recording = RecordingService(
            db=self.db,
            recordings_dir=self.hub["recordings"],
            data_dir=self.data_dir,
        )
        self.runner = WorkflowRunner(
            db=self.db,
            output_dir=self.hub["output"],
            ego_service=self.ego,
            wa_client=self.wa,
            vault_dir=self.hub["vault"],
        )
        self.server = McpServer(
            self.config,
            automation_runtime_provider=lambda: (self.db, self.runner, self.wa),
            pinned_log_dir=self.hub["logs"],
        )
        self._server_lock = threading.RLock()
        self.server.set_event_callback(self._on_mcp_event)
        self.server.register_tools()
        self.bridge = EmbeddedMcpBridge(server=self.server, data_dir=self.data_dir)
        self.session_token = new_session_token()
        self.is_worker = False
        self._started_at_monotonic = time.monotonic()
        self._shutdown_event = threading.Event()
        self._last_preview: dict[str, Any] = {"data_url": "", "url": "", "title": "", "ts": 0}
        self._active_runs: dict[str, threading.Thread] = {}
        self._ego_sync_lock = threading.RLock()
        self._ego_sync: dict[str, Any] = {
            "running": False,
            "mode": "idle",
            "percent": 0,
            "done": 0,
            "total": 0,
            "current": "",
            "message": "Siap",
            "imported_count": 0,
            "failed_count": 0,
            "updated_at": "",
        }
        self._ego_profiles_cache: dict[str, Any] | None = None
        self.split_window_hwnd_cb = None
        try:
            self.db.backfill_conversation_logs()
        except Exception:
            pass
        if auto_start_bridge and str(self.config.get("mcp_endpoint") or "").strip():
            self.bridge.start(
                str(self.config["mcp_endpoint"]).strip(),
                initial_backoff=float(self.config.get("reconnect_initial_seconds") or 1.0),
                max_backoff=float(self.config.get("reconnect_max_seconds") or 30.0),
            )
        if auto_start_bridge:
            self.wa.auto_start_if_linked()
            self.recording.start()
            self.start_ego_account_sync(import_missing=False)

    def shutdown(self) -> None:
        self.recording.stop()
        self.bridge.stop()
        self.wa.shutdown()
        self.db.close()

    def _on_mcp_event(self, event: str, data: dict[str, Any]) -> None:
        """Capture XiaoZhi AI <-> XiaoDesk MCP exchanges live into conversation_logs."""
        try:
            if event == "initialize":
                self.db.log_conversation(
                    category="mcp",
                    actor="xiaozhi",
                    direction="in",
                    title="XiaoZhi terhubung (MCP initialize)",
                    detail=f"protocol={data.get('protocolVersion', '')}",
                    status="ok",
                )
                return
            if event != "tool_call":
                return
            tool = str(data.get("tool") or "unknown")
            ok = bool(data.get("success", False))
            dur = int(data.get("duration_ms") or 0)
            cat = (
                "automation" if tool.startswith("automation.")
                else "ego" if tool.startswith("ego.")
                else "wa" if "wa" in tool
                else "mcp"
            )
            args_prev = str(data.get("arguments_preview") or "").strip()
            res_prev = str(data.get("result_preview") or "").strip()
            err = str(data.get("error") or "").strip()
            detail_parts = []
            if args_prev and args_prev != "{}":
                detail_parts.append(f"XiaoZhi → XiaoDesk args: {args_prev}")
            if err:
                detail_parts.append(f"Error: {err}")
            elif res_prev:
                detail_parts.append(f"XiaoDesk → XiaoZhi hasil: {res_prev}")
            self.db.log_conversation(
                category=cat,
                actor="xiaozhi",
                direction="in" if not ok else "out",
                title=f"MCP {tool} ({'OK' if ok else 'GAGAL'})",
                detail="\n".join(detail_parts)[:1800],
                status="ok" if ok else "error",
                duration_ms=dur,
            )
        except Exception:
            pass

    def get_mcp_endpoint_masked(self) -> tuple[bool, str]:
        from src.bridge.ws_bridge import mask_endpoint_url

        ep = str(self.config.get("mcp_endpoint") or "").strip()
        return bool(ep), (mask_endpoint_url(ep) if ep else "")

    def _set_ego_sync(self, **kwargs: Any) -> None:
        from datetime import datetime, timezone

        with self._ego_sync_lock:
            self._ego_sync.update(kwargs)
            self._ego_sync["updated_at"] = datetime.now(timezone.utc).astimezone().strftime("%H:%M:%S")

    def get_ego_sync_status(self) -> dict[str, Any]:
        with self._ego_sync_lock:
            return dict(self._ego_sync)

    def start_ego_account_sync(self, *, import_missing: bool = False) -> dict[str, Any]:
        """Run background Ego Lite <-> Chrome/Edge account refresh (or 1-click import_all) with live % progress."""
        with self._ego_sync_lock:
            if self._ego_sync.get("running"):
                return dict(self._ego_sync)
            mode = "import_all" if import_missing else "refresh"
            self._ego_sync.update({
                "running": True,
                "mode": mode,
                "percent": 5,
                "done": 0,
                "total": 0,
                "current": "",
                "imported_count": 0,
                "failed_count": 0,
                "message": "Memulai sinkronisasi akun Google...",
            })

        def _run() -> None:
            try:
                if not find_ego_binary():
                    self._set_ego_sync(running=False, percent=0, message="Ego Lite belum terpasang.")
                    return
                self._set_ego_sync(percent=25, current="Ego Lite", message="Memindai profil aktif Ego Lite...")
                prof_res = asyncio.run(self.ego.list_profiles())
                self._ego_profiles_cache = prof_res
                ego_n = len(prof_res.get("profiles") or [])
                ext_list = [p for p in (prof_res.get("chrome_profiles") or []) if p.get("email")]
                missing = [p for p in ext_list if not p.get("imported")]

                if not import_missing:
                    self._set_ego_sync(
                        running=False,
                        percent=100,
                        done=ego_n,
                        total=max(1, ego_n + len(missing)),
                        current="",
                        message=f"Sinkron selesai: {ego_n} profil Ego Lite, {len(missing)} email Chrome/Edge siap diimpor.",
                    )
                    return

                if not missing:
                    self._set_ego_sync(running=False, percent=100, done=0, total=0, current="", message="Semua akun Google Chrome/Edge sudah ada di Ego Lite.")
                    return

                imported_cnt = 0
                failed_cnt = 0
                err_notes: list[str] = []
                total = len(missing)
                for i, cp in enumerate(missing, start=1):
                    email = str(cp.get("email") or cp.get("id") or "")
                    browser = str(cp.get("browser") or cp.get("source") or "chrome").lower()
                    dir_name = str(cp.get("id") or "Default")
                    pct = min(96, int(25 + ((i - 1) / total) * 70))
                    self._set_ego_sync(percent=pct, done=i - 1, total=total, current=email, message=f"Mengimpor {email} ({i}/{total})...")
                    try:
                        r = asyncio.run(self.ego.import_profile(browser=browser, profile=dir_name))
                        if r.get("status") == "success":
                            imported_cnt += 1
                        else:
                            failed_cnt += 1
                            reason = str(r.get("message") or "gagal")
                            try:
                                j = json.loads(reason)
                                fds = j.get("failure_details") or []
                                if fds:
                                    reason = str(fds[0].get("failure_code_name") or fds[0].get("message") or reason)
                            except Exception:
                                pass
                            err_notes.append(f"{email}: {reason[:90]}")
                    except Exception as exc_one:
                        failed_cnt += 1
                        err_notes.append(f"{email}: {str(exc_one)[:90]}")
                self._ego_profiles_cache = asyncio.run(self.ego.list_profiles())
                summary_msg = f"Impor selesai: {imported_cnt} berhasil, {failed_cnt} gagal."
                if err_notes:
                    summary_msg += f" ({err_notes[0]})"
                self._set_ego_sync(
                    running=False,
                    percent=100,
                    done=total,
                    total=total,
                    current="",
                    imported_count=imported_cnt,
                    failed_count=failed_cnt,
                    errors=err_notes[:10],
                    message=summary_msg,
                )
                try:
                    self.db.log_conversation(
                        category="ego",
                        actor="engine",
                        direction="internal",
                        title=f"Sinkron akun Chrome → Ego Lite ({imported_cnt}/{total})",
                        detail=("Berhasil: " + str(imported_cnt) + ", Gagal: " + str(failed_cnt) + ("\n" + "\n".join(err_notes) if err_notes else "")),
                        status="ok" if failed_cnt == 0 else "warn",
                    )
                except Exception:
                    pass
            except Exception as exc:
                self._set_ego_sync(running=False, percent=0, current="", message=f"Gagal sinkron: {str(exc)[:140]}")

        threading.Thread(target=_run, name="XiaoDeskEgoSync", daemon=True).start()
        return self.get_ego_sync_status()

    def refresh_ego_preview(self, *, space: str = "auto", page_label: str = "") -> dict[str, Any]:
        """Capture lightweight viewport screenshot from already-logged-in Ego Lite (zero re-login!)."""
        if not find_ego_binary():
            return {"status": "error", "message": f"Ego Lite belum terpasang. Unduh di {EGO_DOWNLOAD_URL}"}
        chosen_space = (space or "auto").strip() or "auto"
        chosen_label = (page_label or "").strip()
        active_info: dict[str, Any] | None = None
        active_fresh = False
        try:
            active_info = self.ego.read_active_space()
            if active_info:
                ts = float(active_info.get("ts") or 0)
                active_fresh = bool(ts > 0 and 0 <= (time.time() - ts) <= 900)
        except Exception:
            active_info, active_fresh = None, False

        if chosen_space.lower() == "auto":
            if active_fresh and active_info and active_info.get("space"):
                chosen_space = str(active_info["space"])
                if not chosen_label:
                    chosen_label = str(active_info.get("page_label") or "p1")
            else:
                try:
                    sp_res = asyncio.run(self.ego.list_spaces())
                    spaces = sp_res.get("spaces") or []
                    active = (
                        next((s for s in spaces if s.get("is_active")), None)
                        or next((s for s in spaces if s.get("ownership") == "agent"), None)
                        or next((s for s in spaces if str(s.get("name") or "").startswith("xiaodesk-")), None)
                        or next((s for s in spaces if str(s.get("name") or "") == "xiaovox"), None)
                        or (spaces[0] if spaces else None)
                    )
                    chosen_space = str(active.get("name") or active.get("id") or "xiaovox") if active else "xiaovox"
                except Exception:
                    chosen_space = "xiaovox"
        shot_dir = self.hub["output"] / "Screenshots"
        shot_dir.mkdir(parents=True, exist_ok=True)
        res = asyncio.run(
            self.ego.screenshot(
                space=chosen_space,
                page_label=chosen_label or "p1",
                filename="_live_preview.png",
                full_page=False,
            )
        )
        if res.get("status") != "success":
            return res
        p = Path(res["path"])
        if not p.is_file():
            return {"status": "error", "message": "Preview screenshot tidak ditemukan."}
        raw = p.read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
        res_space = str(res.get("space") or chosen_space)
        is_active_match = bool(active_fresh and active_info and str(active_info.get("space") or "") == res_space)
        data = {
            "status": "success",
            "data_url": f"data:image/png;base64,{b64}",
            "url": res.get("url", ""),
            "title": res.get("title", ""),
            "space": res_space,
            "page_label": res.get("page_label", chosen_label or "p1"),
            "active": is_active_match,
            "active_space": active_info if active_fresh else None,
            "ts": int(time.time()),
        }
        self._last_preview = data
        return data

    def get_folder_presets(self) -> list[dict[str, str]]:
        home = Path.home()
        candidates = [
            ("Output XiaoDesk", self.hub["output"]),
            ("Downloads", home / "Downloads"),
            ("Documents", home / "Documents"),
            ("Desktop", home / "Desktop"),
            ("Vault Obsidian", self.hub["vault"]),
            ("Log XiaoDesk", self.hub["logs"]),
        ]
        return [{"label": lbl, "path": str(p.resolve())} for lbl, p in candidates if p.exists()]

    def pick_folder_dialog(self) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"status": "error", "message": "Dialog folder Windows hanya tersedia di Windows."}
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$dlg.Description = 'Pilih folder untuk node Automation XiaoDesk'; "
            "$dlg.ShowNewFolderButton = $true; "
            "if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($dlg.SelectedPath) }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=90,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            chosen = (proc.stdout or "").strip()
            if not chosen:
                return {"status": "cancelled", "path": ""}
            return {"status": "success", "path": chosen}
        except Exception as exc:
            return {"status": "error", "message": f"Gagal membuka dialog folder: {exc}"}

    def apply_split_screen(self) -> dict[str, Any]:
        """Snap XiaoDesk app to left 40% and Ego Lite window to right 60% of Windows work area."""
        if sys.platform != "win32":
            return {"status": "error", "message": "Mode Split-Screen saat ini khusus Windows."}
        import ctypes

        user32 = ctypes.windll.user32

        class _Rect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        work = _Rect()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)
        total_w = work.right - work.left
        total_h = work.bottom - work.top
        left_w = int(total_w * 0.42)
        right_w = total_w - left_w

        from src.mcp.tools.desktop.service import _focus_hwnd_win32, focus_process_window_win32

        app_win = focus_process_window_win32(["XiaoDesk Desktop"], timeout_seconds=0.8)
        ego_gui = find_ego_gui_binary()
        ego_win = focus_process_window_win32(["ego.exe", "ego lite"], timeout_seconds=0.8)
        if ego_win is None and ego_gui:
            subprocess.Popen([ego_gui], creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
            ego_win = focus_process_window_win32(["ego.exe", "ego lite"], timeout_seconds=3.5)

        moved_app = False
        moved_ego = False
        if app_win:
            user32.ShowWindow(app_win["hwnd"], 9)
            user32.MoveWindow(app_win["hwnd"], work.left, work.top, left_w, total_h, True)
            moved_app = True
        if ego_win:
            user32.ShowWindow(ego_win["hwnd"], 9)
            user32.MoveWindow(ego_win["hwnd"], work.left + left_w, work.top, right_w, total_h, True)
            _focus_hwnd_win32(ego_win["hwnd"])
            moved_ego = True
        return {
            "status": "success" if (moved_app or moved_ego) else "warning",
            "moved_app": moved_app,
            "moved_ego": moved_ego,
            "message": (
                "Mode Split-Screen aktif (XiaoDesk kiri, Ego Lite kanan)."
                if (moved_app or moved_ego)
                else "Jendela belum ditemukan. Pastikan XiaoDesk Desktop & Ego Lite terbuka."
            ),
        }


def _make_handler(state: DesktopAppState):
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            pass

        def _send_json(self, code: int, payload: dict[str, Any], req_id: str, t0: float, err: str = "") -> None:
            dur = int((time.perf_counter() - t0) * 1000)
            payload.setdefault("req_id", req_id)
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Request-Id", req_id)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            if self.path.startswith("/api/") and not self.path.startswith(("/api/metrics/live", "/api/worker/ping")):
                try:
                    state.db.log_request(req_id, self.command, self.path.split("?", 1)[0], code, dur, error=err)
                except Exception:
                    pass

        def _check_auth(self) -> bool:
            # Strict Origin check when sent by browsers (blocks cross-site web pages!)
            origin = str(self.headers.get("Origin") or "").strip()
            if origin and not origin.startswith(("http://127.0.0.1:", "http://localhost:")):
                return False
            tok = str(self.headers.get("X-XiaoDesk-Token") or "").strip()
            return constant_time_equal(tok, state.session_token)

        def _read_json(self, max_bytes: int = 2_000_000) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length > max_bytes:
                raise ValueError("Payload terlalu besar.")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8")) if raw.strip() else {}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            req_id = str(self.headers.get("X-Request-Id") or "").strip() or new_id("req")
            t0 = time.perf_counter()

            # Static frontend files
            if not path.startswith("/api/"):
                rel = "index.html" if path in ("/", "") else path.lstrip("/")
                target = (_STATIC_DIR / rel).resolve()
                try:
                    target.relative_to(_STATIC_DIR.resolve())
                except ValueError:
                    self.send_error(403)
                    return
                if not target.is_file():
                    self.send_error(404)
                    return
                raw = target.read_bytes()
                if target.name == "index.html":
                    raw = raw.replace(b"__XIAODESK_TOKEN__", state.session_token.encode("ascii"))
                mime = _MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
                return

            # Audio playback endpoint (HTML <audio> uses ?token= since it cannot send custom headers)
            if path == "/api/recordings/audio":
                hdr_tok = str(self.headers.get("X-XiaoDesk-Token") or "").strip()
                qs_tok = (qs.get("token") or [""])[0].strip()
                if not (constant_time_equal(hdr_tok, state.session_token) or constant_time_equal(qs_tok, state.session_token)):
                    self._send_json(401, {"status": "error", "message": "Token sesi tidak valid."}, req_id, t0, err="unauthorized")
                    return
                rec_id = (qs.get("rec_id") or qs.get("id") or [""])[0].strip()
                rec = state.db.get_recording(rec_id)
                if not rec:
                    self.send_error(404)
                    return
                audio_p = Path(rec["file_path"]).resolve()
                try:
                    audio_p.relative_to(state.hub["recordings"].resolve())
                except ValueError:
                    self.send_error(403)
                    return
                if not audio_p.is_file():
                    self.send_error(404)
                    return
                ext = audio_p.suffix.lower()
                audio_mime = {
                    ".ogg": "audio/ogg",
                    ".wav": "audio/wav",
                    ".webm": "audio/webm",
                    ".mp3": "audio/mpeg",
                    ".m4a": "audio/mp4",
                }.get(ext, "application/octet-stream")
                total_len = audio_p.stat().st_size
                range_hdr = str(self.headers.get("Range") or "").strip()
                start = 0
                end = total_len - 1
                status_code = 200
                if range_hdr.startswith("bytes="):
                    try:
                        r_part = range_hdr[6:].split(",")[0].strip()
                        r_start, r_end = r_part.split("-", 1)
                        if r_start:
                            start = max(0, int(r_start))
                        if r_end:
                            end = min(total_len - 1, int(r_end))
                        if start <= end < total_len:
                            status_code = 206
                    except Exception:
                        start, end, status_code = 0, total_len - 1, 200
                chunk_len = max(0, end - start + 1)
                with open(audio_p, "rb") as fh:
                    fh.seek(start)
                    data = fh.read(chunk_len)
                self.send_response(status_code)
                self.send_header("Content-Type", audio_mime)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(data)))
                if status_code == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total_len}")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return

            if not self._check_auth():
                self._send_json(401, {"status": "error", "message": "Token sesi tidak valid."}, req_id, t0, err="unauthorized")
                return

            try:
                if path == "/api/worker/ping":
                    self._send_json(200, {
                        "status": "success",
                        "alive": True,
                        "pid": os.getpid(),
                        "is_worker": bool(state.is_worker),
                        "uptime_sec": int(time.monotonic() - state._started_at_monotonic),
                    }, req_id, t0)
                    return

                if path == "/api/worker/status":
                    mcp_ok, mcp_preview = state.get_mcp_endpoint_masked()
                    self._send_json(200, {
                        "status": "success",
                        "pid": os.getpid(),
                        "is_worker": bool(state.is_worker),
                        "uptime_sec": int(time.monotonic() - state._started_at_monotonic),
                        "mcp_configured": mcp_ok,
                        "mcp_preview": mcp_preview,
                        "mcp_bridge": state.bridge.status(),
                        "wa": state.wa.status(),
                        "total_tools": len(state.server.tools),
                        "namespaces": state.server.namespace_counts(),
                        "db_counts": state.db.counts_summary(),
                        "data_dir": str(state.data_dir),
                    }, req_id, t0)
                    return

                if path == "/api/overview":
                    state.db.sync_output_dir(state.hub["output"])
                    state.db.sync_cli_tool_logs(state.hub["logs"])
                    mcp_ok, mcp_preview = state.get_mcp_endpoint_masked()
                    ego_cli = find_ego_binary()
                    ego_gui = find_ego_gui_binary()
                    self._send_json(200, {
                        "status": "success",
                        "app_version": SystemConstants.APP_VERSION,
                        "mcp_configured": mcp_ok,
                        "mcp_preview": mcp_preview,
                        "mcp_bridge": state.bridge.status(),
                        "total_tools": len(state.server.tools),
                        "namespaces": state.server.namespace_counts(),
                        "ego_cli_found": bool(ego_cli),
                        "ego_gui_found": bool(ego_gui),
                        "ego_download_url": EGO_DOWNLOAD_URL,
                        "officecli_found": bool(find_officecli_binary()),
                        "wa": state.wa.status(),
                        "runtime": collect_runtime_metrics(),
                        "db_counts": state.db.counts_summary(),
                        "hub_dir": str(state.hub["home"]),
                        "output_dir": str(state.hub["output"]),
                        "worker": {
                            "mode": "background_worker" if state.is_worker else "embedded",
                            "pid": os.getpid(),
                            "uptime_sec": int(time.monotonic() - state._started_at_monotonic),
                        },
                        "xiaozhi_prompt": _XIAOZHI_PROMPT_TEMPLATE,
                        "supported_skills": list(SUPPORTED_SKILLS),
                    }, req_id, t0)
                    return

                if path == "/api/metrics/live":
                    self._send_json(200, {"status": "success", "runtime": collect_runtime_metrics()}, req_id, t0)
                    return

                if path == "/api/storage":
                    rep = collect_storage_report(
                        hub_dir=state.hub["home"],
                        output_dir=state.hub["output"],
                        vault_dir=state.hub["vault"],
                        log_dir=state.hub["logs"],
                        db=state.db,
                        wa_session_dir=state.wa.auth_dir,
                    )
                    self._send_json(200, {"status": "success", **rep}, req_id, t0)
                    return

                if path == "/api/files":
                    q = (qs.get("q") or [""])[0]
                    cat = (qs.get("category") or [""])[0]
                    state.db.sync_output_dir(state.hub["output"])
                    files = state.db.search_files(q, category=cat, limit=120)
                    for f in files:
                        f["exists"] = Path(f["full_path"]).is_file()
                    self._send_json(200, {"status": "success", "files": files}, req_id, t0)
                    return

                if path == "/api/presets/folders":
                    self._send_json(200, {"status": "success", "folders": state.get_folder_presets()}, req_id, t0)
                    return

                if path == "/api/workflows":
                    self._send_json(200, {"status": "success", "workflows": state.db.list_workflows()}, req_id, t0)
                    return

                if path.startswith("/api/workflows/") and path.endswith("/preflight"):
                    parts = path.split("/")
                    if len(parts) < 5 or not parts[3]:
                        self._send_json(400, {"status": "error", "message": "ID workflow tidak valid."}, req_id, t0)
                        return
                    self._send_json(200, {"status": "success", "preflight": state.runner.preflight_check(parts[3])}, req_id, t0)
                    return

                if path.startswith("/api/workflows/") and path.endswith("/runs"):
                    parts = path.split("/")
                    if len(parts) < 5 or not parts[3]:
                        self._send_json(400, {"status": "error", "message": "ID workflow tidak valid."}, req_id, t0)
                        return
                    wf_id = parts[3]
                    self._send_json(200, {"status": "success", "runs": state.db.list_runs(wf_id=wf_id, limit=25)}, req_id, t0)
                    return

                if path.startswith("/api/workflows/"):
                    parts = path.split("/")
                    if len(parts) < 4 or not parts[3]:
                        self._send_json(400, {"status": "error", "message": "ID workflow tidak valid."}, req_id, t0)
                        return
                    wf_id = parts[3]
                    wf = state.db.get_workflow(wf_id)
                    if not wf:
                        self._send_json(404, {"status": "error", "message": "Workflow tidak ditemukan."}, req_id, t0)
                        return
                    self._send_json(200, {"status": "success", "workflow": wf}, req_id, t0)
                    return

                if path == "/api/runs":
                    self._send_json(200, {"status": "success", "runs": state.db.list_runs(limit=30)}, req_id, t0)
                    return

                if path.startswith("/api/runs/") and not path.endswith(("/cancel", "/retry")):
                    parts = path.split("/")
                    if len(parts) < 4 or not parts[3]:
                        self._send_json(400, {"status": "error", "message": "ID run tidak valid."}, req_id, t0)
                        return
                    run_detail = state.db.get_run(parts[3])
                    if not run_detail:
                        self._send_json(404, {"status": "error", "message": "Riwayat run tidak ditemukan."}, req_id, t0)
                        return
                    self._send_json(200, {"status": "success", "run": run_detail}, req_id, t0)
                    return

                if path == "/api/ego/spaces":
                    res = asyncio.run(state.ego.list_spaces()) if find_ego_binary() else {"status": "error", "spaces": [], "message": f"Ego Lite belum terpasang: {EGO_DOWNLOAD_URL}"}
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/ego/profiles":
                    res = asyncio.run(state.ego.list_profiles()) if find_ego_binary() else {"status": "error", "profiles": [], "message": f"Ego Lite belum terpasang: {EGO_DOWNLOAD_URL}"}
                    if isinstance(res, dict):
                        res["sync"] = state.get_ego_sync_status()
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/ego/sync-status":
                    self._send_json(200, {"status": "success", "sync": state.get_ego_sync_status()}, req_id, t0)
                    return

                if path == "/api/setup/status":
                    ego_cli = bool(find_ego_binary())
                    ego_gui = bool(find_ego_gui_binary())
                    rec_cfg = state.recording.get_config(include_token=False)
                    self._send_json(
                        200,
                        {
                            "status": "success",
                            "setup": {
                                "completed": str(state.db.get_setting("onboarding_completed", "0")) == "1",
                                "ego_installed": ego_cli or ego_gui,
                                "ego_cli_found": ego_cli,
                                "ego_gui_found": ego_gui,
                                "ego_download_url": EGO_DOWNLOAD_URL,
                                "ego_sync": state.get_ego_sync_status(),
                                "relay_status": rec_cfg.get("relay_status") or "disconnected",
                                "relay_configured": bool(rec_cfg.get("relay_configured")),
                                "relay_url": rec_cfg.get("relay_url") or "",
                                "local_stt": rec_cfg.get("local_stt") or {},
                            },
                        },
                        req_id,
                        t0,
                    )
                    return

                if path == "/api/update/check":
                    force = (qs.get("force") or ["0"])[0] == "1"
                    rep = check_for_update(get_project_root(), fetch=True, force=force)
                    self._send_json(200, {"status": "success", **rep}, req_id, t0)
                    return

                if path == "/api/ego/preview":
                    sp = (qs.get("space") or ["auto"])[0]
                    lbl = (qs.get("page_label") or [""])[0]
                    res = state.refresh_ego_preview(space=sp, page_label=lbl)
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/accounts":
                    from src.utils.google_accounts import load_accounts

                    accounts = load_accounts(state.hub["output"])
                    cached_profiles = (state._ego_profiles_cache or {}).get("profiles") or []
                    profile_ids = {str(p.get("id") or "") for p in cached_profiles}
                    for acc in accounts:
                        acc["profile_available"] = bool(acc.get("ego_profile_id")) and (
                            not profile_ids or acc.get("ego_profile_id") in profile_ids
                        )
                    self._send_json(200, {
                        "status": "success",
                        "count": len(accounts),
                        "accounts": accounts,
                        "default_account": next((a for a in accounts if a.get("is_default")), None),
                    }, req_id, t0)
                    return

                if path == "/api/mcp/status":
                    mcp_ok, mcp_preview = state.get_mcp_endpoint_masked()
                    wa_st = state.wa.status()
                    self._send_json(200, {
                        "status": "success",
                        "mcp_bridge": state.bridge.status(),
                        "mcp_configured": mcp_ok,
                        "mcp_preview": mcp_preview,
                        "total_tools": len(state.server.tools),
                        "namespaces": state.server.namespace_counts(),
                        "wa_status": wa_st.get("status", "disconnected"),
                        "wa_phone": wa_st.get("phone", ""),
                        "recording_active": bool(state.recording._active_sessions),
                        "worker": {
                            "mode": "background_worker" if state.is_worker else "embedded",
                            "pid": os.getpid(),
                            "uptime_sec": int(time.monotonic() - state._started_at_monotonic),
                        },
                    }, req_id, t0)
                    return

                if path == "/api/wa/status":
                    self._send_json(200, {"status": "success", "wa": state.wa.status(), "deliveries": state.db.list_wa_deliveries(30)}, req_id, t0)
                    return

                if path == "/api/logs":
                    state.db.sync_cli_tool_logs(state.hub["logs"])
                    only_failed = (qs.get("failed") or ["0"])[0] == "1"
                    data = state.db.list_recent_logs(limit=100, only_failed=only_failed)
                    self._send_json(200, {"status": "success", **data}, req_id, t0)
                    return

                if path == "/api/conversation-logs":
                    state.db.sync_cli_tool_logs(state.hub["logs"])
                    state.db.backfill_conversation_logs()
                    cat = (qs.get("category") or ["all"])[0]
                    q = (qs.get("q") or [""])[0]
                    lim = int((qs.get("limit") or ["150"])[0] or 150)
                    items = state.db.list_conversation_logs(category=cat, query=q, limit=lim)
                    self._send_json(200, {"status": "success", "items": items}, req_id, t0)
                    return

                if path == "/api/trace":
                    tid = (qs.get("id") or [""])[0]
                    self._send_json(200, {"status": "success", **state.db.trace_id(tid)}, req_id, t0)
                    return

                if path == "/api/memory":
                    from src.mcp.tools.memory.service import MemoryVaultService

                    mem = MemoryVaultService(vault_dir=state.hub["vault"], log_dir=state.hub["logs"], output_dir=state.hub["output"])
                    brief = asyncio.run(mem.get_recent(days=3))
                    habits_p = state.hub["vault"] / "profile" / "HABITS.md"
                    lessons_p = state.hub["vault"] / "lessons" / "AUTO_LESSONS.md"
                    self._send_json(200, {
                        "status": "success",
                        "brief": brief,
                        "habits_md": habits_p.read_text(encoding="utf-8", errors="replace")[:8000] if habits_p.is_file() else "",
                        "lessons_md": lessons_p.read_text(encoding="utf-8", errors="replace")[:8000] if lessons_p.is_file() else "",
                    }, req_id, t0)
                    return

                if path == "/api/tools/list":
                    tools_out = [
                        {
                            "name": t.name,
                            "description": (t.description or "")[:180],
                        }
                        for t in state.server.tools
                    ]
                    self._send_json(200, {"status": "success", "count": len(tools_out), "tools": tools_out}, req_id, t0)
                    return

                if path == "/api/settings":
                    from src.desktop_app.automation_ai_executor import resolve_automation_executor

                    mcp_ok, mcp_preview = state.get_mcp_endpoint_masked()
                    api_key = str(state.db.get_setting("llm_api_key", "") or "")
                    auto_exec = resolve_automation_executor(state.db)
                    self._send_json(200, {
                        "status": "success",
                        "mcp_configured": mcp_ok,
                        "mcp_preview": mcp_preview,
                        "enabled_namespaces": list(state.config.get("enabled_namespaces") or ALL_NAMESPACES),
                        "all_namespaces": list(ALL_NAMESPACES),
                        "llm_base_url": str(state.db.get_setting("llm_base_url", "https://api.openai.com/v1") or ""),
                        "llm_model": str(state.db.get_setting("llm_model", "gpt-4o-mini") or ""),
                        "llm_api_key_set": bool(api_key),
                        "llm_api_key_preview": mask_secret_preview(api_key),
                        "automation_ai_mode": auto_exec["mode"],
                        "automation_custom_cli": auto_exec.get("custom_cli", ""),
                        "automation_executor": auto_exec,
                        "folder_whitelist": state.db.get_setting("folder_whitelist", [], is_json=True) or [],
                        "autostart_enabled": get_windows_autostart(),
                        "minimize_to_tray": bool(state.db.get_setting("minimize_to_tray", "1") == "1"),
                    }, req_id, t0)
                    return

                if path == "/api/recordings":
                    q = (qs.get("q") or [""])[0]
                    items = state.db.list_recordings(query=q, limit=120)
                    cfg = state.recording.get_config(include_token=False)
                    self._send_json(200, {
                        "status": "success",
                        "items": items,
                        "config": cfg,
                    }, req_id, t0)
                    return

                if path == "/api/recordings/config":
                    inc = (qs.get("reveal") or ["0"])[0] == "1"
                    self._send_json(200, {
                        "status": "success",
                        "config": state.recording.get_config(include_token=inc),
                    }, req_id, t0)
                    return

                self._send_json(404, {"status": "error", "message": f"Endpoint tidak ditemukan: {path}"}, req_id, t0)
            except Exception as exc:
                self._send_json(500, {"status": "error", "message": str(exc)}, req_id, t0, err=str(exc))

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            req_id = str(self.headers.get("X-Request-Id") or "").strip() or new_id("req")
            t0 = time.perf_counter()

            if not self._check_auth():
                self._send_json(401, {"status": "error", "message": "Token sesi tidak valid."}, req_id, t0, err="unauthorized")
                return

            try:
                body = self._read_json(max_bytes=45_000_000 if path == "/api/recordings/upload" else 2_000_000)

                if path == "/api/recordings/config":
                    cfg = state.recording.update_config(body)
                    self._send_json(200, {"status": "success", "config": cfg, "message": "Pengaturan perekaman tersimpan."}, req_id, t0)
                    return

                if path in ("/api/recordings/generate-link", "/api/recordings/rotate-token"):
                    cfg = state.recording.generate_new_link()
                    self._send_json(200, {"status": "success", "config": cfg, "message": "Link perekaman baru berhasil dibuat. Link lama otomatis nonaktif."}, req_id, t0)
                    return

                if path == "/api/recordings/reconnect":
                    state.recording.trigger_reconnect()
                    cfg = state.recording.get_config(include_token=False)
                    self._send_json(200, {"status": "success", "config": cfg, "message": "Menghubungkan ulang ke Cloudflare Relay..."}, req_id, t0)
                    return

                if path == "/api/recordings/upload":
                    rec = state.recording.save_uploaded_recording(
                        audio_b64=str(body.get("audio_b64") or ""),
                        audio_format=str(body.get("audio_format") or "webm"),
                        duration_sec=float(body.get("duration_sec") or 0.0),
                        title=str(body.get("title") or ""),
                    )
                    self._send_json(200, {"status": "success", "recording": rec, "message": f"{rec.get('title', 'Rekaman')} tersimpan."}, req_id, t0)
                    return

                if path == "/api/recordings/transcribe":
                    rec_id = str(body.get("rec_id") or "").strip()
                    res = state.recording.start_transcribe_async(rec_id)
                    self._send_json(200 if res.get("status") == "success" else 404, res, req_id, t0)
                    return

                if path == "/api/recordings/install-local-stt":
                    model_name = str(body.get("model") or "small").strip()
                    res = state.recording.start_install_local_stt(model_name=model_name)
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/recordings/delete-local-stt-model":
                    model_name = str(body.get("model") or "").strip()
                    res = state.recording.delete_local_stt_model(model_name=model_name)
                    self._send_json(200 if res.get("status") == "success" else 400, res, req_id, t0)
                    return

                if path == "/api/recordings/rename":
                    rec_id = str(body.get("rec_id") or "").strip()
                    title = str(body.get("title") or "").strip()
                    rec = state.db.update_recording_title(rec_id, title)
                    if not rec:
                        self._send_json(400, {"status": "error", "message": "Judul atau ID rekaman tidak valid."}, req_id, t0)
                        return
                    self._send_json(200, {"status": "success", "recording": rec}, req_id, t0)
                    return

                if path == "/api/recordings/delete":
                    rec_id = str(body.get("rec_id") or "").strip()
                    rec = state.db.delete_recording(rec_id)
                    if not rec:
                        self._send_json(404, {"status": "error", "message": "Rekaman tidak ditemukan."}, req_id, t0)
                        return
                    p = Path(rec["file_path"]).resolve()
                    try:
                        p.relative_to(state.hub["recordings"].resolve())
                        if p.is_file():
                            p.unlink()
                    except ValueError:
                        pass
                    self._send_json(200, {"status": "success", "deleted": rec_id}, req_id, t0)
                    return

                if path == "/api/workflows":
                    from src.desktop_app.workflow_engine import validate_workflow_nodes

                    wf_nodes = list(body.get("nodes") or [])
                    wf_issues = validate_workflow_nodes(wf_nodes)
                    if wf_issues:
                        summary = "; ".join(it["message"] for it in wf_issues[:3])
                        if len(wf_issues) > 3:
                            summary += f" (+{len(wf_issues) - 3} lainnya)"
                        self._send_json(400, {
                            "status": "error",
                            "message": f"Tidak bisa menyimpan — {summary}",
                            "invalid_nodes": wf_issues,
                        }, req_id, t0, err="validation_failed")
                        return
                    saved = state.db.save_workflow(
                        wf_id=str(body.get("wf_id") or ""),
                        name=str(body.get("name") or "Workflow Baru"),
                        description=str(body.get("description") or ""),
                        nodes=wf_nodes,
                        edges=list(body.get("edges") or []),
                    )
                    self._send_json(200, {"status": "success", "workflow": saved}, req_id, t0)
                    return

                if path.startswith("/api/workflows/") and path.endswith("/run"):
                    parts = path.split("/")
                    if len(parts) < 5 or not parts[3]:
                        self._send_json(400, {"status": "error", "message": "ID workflow tidak valid."}, req_id, t0)
                        return
                    wf_id = parts[3]
                    if not state.db.get_workflow(wf_id):
                        self._send_json(404, {"status": "error", "message": f"Workflow '{wf_id}' tidak ditemukan."}, req_id, t0)
                        return
                    max_steps = int(body.get("max_steps") or 0)
                    if body.get("sync", False):
                        res = state.runner.run_workflow_sync(wf_id, req_id=req_id, max_steps=max_steps)
                        self._send_json(200, res, req_id, t0, err=res.get("error", ""))
                        return

                    def _bg() -> None:
                        state.runner.run_workflow_sync(wf_id, req_id=req_id, max_steps=max_steps)

                    th = threading.Thread(target=_bg, daemon=True)
                    th.start()
                    th.join(timeout=0.15)
                    self._send_json(202, {"status": "started", "wf_id": wf_id, "message": "Workflow berjalan di background."}, req_id, t0)
                    return

                if path.startswith("/api/runs/") and path.endswith("/retry"):
                    parts = path.split("/")
                    if len(parts) < 5 or not parts[3]:
                        self._send_json(400, {"status": "error", "message": "ID run tidak valid."}, req_id, t0)
                        return
                    run_id = parts[3]
                    if not state.db.get_run(run_id):
                        self._send_json(404, {"status": "error", "message": f"Riwayat run '{run_id}' tidak ditemukan."}, req_id, t0)
                        return
                    from_node = str(body.get("from_node") or "")
                    skip_node = str(body.get("skip_node") or "")
                    max_steps = int(body.get("max_steps") or 0)
                    if body.get("sync", False):
                        res = state.runner.retry_run_sync(run_id, from_node=from_node, req_id=req_id, max_steps=max_steps, skip_node=skip_node)
                        self._send_json(200, res, req_id, t0, err=res.get("error", ""))
                        return

                    def _bg_retry() -> None:
                        state.runner.retry_run_sync(run_id, from_node=from_node, req_id=req_id, max_steps=max_steps, skip_node=skip_node)

                    th = threading.Thread(target=_bg_retry, daemon=True)
                    th.start()
                    th.join(timeout=0.15)
                    self._send_json(202, {"status": "started", "run_id": run_id, "message": "Mengulang dari node terpilih (meng-upgrade riwayat yang sama)..."}, req_id, t0)
                    return

                if path.startswith("/api/runs/") and path.endswith("/cancel"):
                    parts = path.split("/")
                    if len(parts) < 5 or not parts[3]:
                        self._send_json(400, {"status": "error", "message": "ID run tidak valid."}, req_id, t0)
                        return
                    run_id = parts[3]
                    ok = state.runner.cancel_run(run_id)
                    self._send_json(200, {"status": "success" if ok else "info", "cancelled": ok}, req_id, t0)
                    return

                if path == "/api/docs/create":
                    skill = str(body.get("skill") or "/pdf")
                    title = str(body.get("title") or "Dokumen XiaoDesk")
                    content = str(body.get("content") or "")
                    filename = str(body.get("filename") or "")
                    note = str(body.get("prompt") or "")
                    out_path = generate_document(skill, content=content, output_dir=state.hub["output"], title=title, filename=filename, prompt_note=note)
                    rec = state.db.upsert_file(out_path, category=skill_category(skill), source_kind="skill", req_id=req_id, notes=note or title)
                    state.db.log_tool(f"docs.{skill.lstrip('/')}", status="ok", summary=f"{rec['file_id']} -> {out_path.name}", req_id=req_id)
                    self._send_json(200, {"status": "success", "file": rec}, req_id, t0)
                    return

                if path == "/api/files/open":
                    fid = str(body.get("file_id") or "")
                    rec = state.db.get_file(fid)
                    if not rec:
                        self._send_json(404, {"status": "error", "message": "File tidak ditemukan."}, req_id, t0)
                        return
                    ok = open_in_file_manager(Path(rec["full_path"]), select_file=bool(body.get("reveal", False)))
                    self._send_json(200, {"status": "success" if ok else "error"}, req_id, t0)
                    return

                if path == "/api/files/delete":
                    fid = str(body.get("file_id") or "")
                    if not body.get("confirm", False):
                        self._send_json(400, {"status": "confirmation_required", "message": "Konfirmasi hapus file diperlukan."}, req_id, t0)
                        return
                    rec = state.db.delete_file_record(fid)
                    if not rec:
                        self._send_json(404, {"status": "error", "message": "File tidak ditemukan."}, req_id, t0)
                        return
                    p = Path(rec["full_path"]).resolve()
                    try:
                        p.relative_to(state.hub["output"].resolve())
                        if p.is_file():
                            p.unlink()
                    except ValueError:
                        pass
                    self._send_json(200, {"status": "success", "deleted": fid}, req_id, t0)
                    return

                if path == "/api/ego/open":
                    open_kw: dict[str, Any] = {
                        "space": str(body.get("space") or "xiaovox"),
                        "reuse_existing": bool(body.get("reuse_existing", True)),
                        "bring_to_front": bool(body.get("bring_to_front", True)),
                        "strict_space": bool(body.get("strict_space", False)),
                    }
                    if str(body.get("profile_id") or "").strip():
                        open_kw["profile_id"] = str(body["profile_id"]).strip()
                    res = asyncio.run(state.ego.open_url(str(body.get("url") or ""), **open_kw))
                    state.db.log_tool("ego.open", status="ok" if res.get("status") == "success" else "error", summary=str(body.get("url") or ""), error=str(res.get("message") or "") if res.get("status") != "success" else "", req_id=req_id)
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/update/apply":
                    if not body.get("confirm", False):
                        self._send_json(400, {"status": "confirmation_required", "message": "Konfirmasi update diperlukan."}, req_id, t0)
                        return
                    res = apply_update(get_project_root())
                    self._send_json(200 if res.get("status") == "success" else 500, res, req_id, t0, err=res.get("message", "") if res.get("status") != "success" else "")
                    return

                if path == "/api/ego/focus":
                    res = asyncio.run(state.ego.focus_space(
                        str(body.get("space") or "xiaovox"),
                        page_label=str(body.get("page_label") or ""),
                        snapshot=bool(body.get("snapshot", False)),
                        bring_to_front=True,
                    ))
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/ego/dismiss-notifications":
                    sp = str(body.get("space") or "xiaovox").strip()
                    if not sp or sp == "auto":
                        sp = "xiaovox"
                    res = asyncio.run(state.ego.dismiss_notifications(
                        space=sp,
                        page_label=str(body.get("page_label") or "p1"),
                        close_popup_tabs=bool(body.get("close_popup_tabs", False)),
                        suppress_permissions=bool(body.get("suppress_permissions", True)),
                        native_ui=bool(body.get("native_ui", True)),
                    ))
                    state.db.log_tool(
                        "ego.dismiss_notifications",
                        status="ok" if res.get("status") == "success" else "error",
                        summary=str(res.get("message") or sp),
                        error=str(res.get("message") or "") if res.get("status") != "success" else "",
                        req_id=req_id,
                    )
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/ego/close":
                    res = asyncio.run(state.ego.close_space(
                        str(body.get("space") or ""),
                        confirm_close_user_tabs=bool(body.get("confirm_close_user_tabs", False)),
                    ))
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/ego/screenshot":
                    res = asyncio.run(state.ego.screenshot(
                        space=str(body.get("space") or "xiaovox"),
                        page_label=str(body.get("page_label") or "p1"),
                        full_page=bool(body.get("full_page", False)),
                    ))
                    if res.get("status") == "success" and res.get("path"):
                        rec = state.db.upsert_file(res["path"], category="Screenshots", source_kind="ego", req_id=req_id, notes=f"Screenshot {res.get('url', '')}")
                        res["file_id"] = rec["file_id"]
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/ego/split":
                    self._send_json(200, state.apply_split_screen(), req_id, t0)
                    return

                if path == "/api/ego/import-profile":
                    browser = str(body.get("browser") or "chrome").strip().lower()
                    profile = str(body.get("profile") or "Default").strip()
                    res = asyncio.run(state.ego.import_profile(browser=browser, profile=profile))
                    state.db.log_tool("ego.import_profile", status="ok" if res.get("status") == "success" else "error", summary=f"{browser}:{profile}", error=str(res.get("message") or "") if res.get("status") != "success" else "", req_id=req_id)
                    self._send_json(200, res, req_id, t0)
                    return

                if path == "/api/ego/sync-accounts":
                    import_missing = str(body.get("mode") or "refresh").lower() == "import_all"
                    sync_st = state.start_ego_account_sync(import_missing=import_missing)
                    self._send_json(202, {"status": "success", "sync": sync_st}, req_id, t0)
                    return

                if path == "/api/ego/open-download":
                    import webbrowser

                    webbrowser.open(EGO_DOWNLOAD_URL)
                    self._send_json(200, {"status": "success", "url": EGO_DOWNLOAD_URL, "message": "Halaman unduhan Ego Lite dibuka di browser."}, req_id, t0)
                    return

                if path == "/api/setup/complete":
                    done = bool(body.get("completed", True))
                    state.db.set_setting("onboarding_completed", "1" if done else "0")
                    self._send_json(200, {"status": "success", "completed": done}, req_id, t0)
                    return

                if path == "/api/accounts/import-profiles":
                    from src.utils.google_accounts import import_profiles_to_registry

                    prof_res = asyncio.run(state.ego.list_profiles()) if find_ego_binary() else {}
                    profiles = prof_res.get("profiles") or []
                    created = import_profiles_to_registry(state.hub["output"], profiles)
                    msg = (
                        f"{created} akun Google didaftarkan dari profil Ego Lite."
                        if created
                        else "Semua profil Ego Lite yang punya email sudah terdaftar."
                    )
                    self._send_json(200, {"status": "success", "created": created, "message": msg}, req_id, t0)
                    return

                if path == "/api/accounts":
                    from src.utils.google_accounts import load_accounts, upsert_account

                    acc = upsert_account(
                        state.hub["output"],
                        acc_id=str(body.get("acc_id") or "").strip(),
                        label=str(body.get("label") or ""),
                        email=str(body.get("email") or ""),
                        ego_profile_id=str(body.get("ego_profile_id") or ""),
                        ego_profile_name=str(body.get("ego_profile_name") or ""),
                        is_default=(bool(body.get("is_default")) if "is_default" in body else None),
                    )
                    accounts = load_accounts(state.hub["output"])
                    self._send_json(200, {
                        "status": "success",
                        "account": acc,
                        "accounts": accounts,
                        "message": f"Akun Google {acc['email']} disimpan.",
                    }, req_id, t0)
                    return

                if path == "/api/mcp/start":
                    ep = str(body.get("mcp_endpoint") or state.config.get("mcp_endpoint") or "").strip()
                    st = state.bridge.start(
                        ep,
                        initial_backoff=float(state.config.get("reconnect_initial_seconds") or 1.0),
                        max_backoff=float(state.config.get("reconnect_max_seconds") or 30.0),
                    )
                    self._send_json(200, {"status": "success" if st["state"] not in ("error", "conflict") else st["state"], "mcp_bridge": st}, req_id, t0)
                    return

                if path == "/api/mcp/stop":
                    st = state.bridge.stop()
                    self._send_json(200, {"status": "success", "mcp_bridge": st}, req_id, t0)
                    return

                if path == "/api/wa/pair":
                    res = state.wa.start_pairing(phone=str(body.get("phone") or ""))
                    self._send_json(200, {"status": "success" if res.get("status") != "error" else "error", "wa": res}, req_id, t0)
                    return

                if path == "/api/wa/send":
                    fid = str(body.get("file_id") or "")
                    fpath = str(body.get("file_path") or "").strip()
                    if fid and not fpath:
                        rec = state.db.get_file(fid)
                        if not rec:
                            self._send_json(404, {"status": "error", "message": "File ID tidak ditemukan."}, req_id, t0)
                            return
                        fpath = rec["full_path"]
                    elif fpath:
                        resolved_fp = resolve_whitelisted_path(fpath, state.runner.allowed_roots())
                        fpath = str(resolved_fp)
                    res = state.wa.send_output(caption=str(body.get("caption") or ""), file_path=fpath, file_id=fid, req_id=req_id)
                    self._send_json(200, res, req_id, t0, err=res.get("message", "") if res.get("status") != "success" else "")
                    return

                if path == "/api/wa/disconnect":
                    res = state.wa.disconnect()
                    self._send_json(200, {"status": "success", "wa": res}, req_id, t0)
                    return

                if path == "/api/emergency-stop":
                    cancelled = state.runner.cancel_all_runs()
                    state.db.log_tool(
                        "emergency_stop",
                        status="ok",
                        summary=f"Stop darurat: {cancelled} run dibatalkan.",
                        req_id=req_id,
                    )
                    msg = (
                        f"Stop darurat aktif — {cancelled} workflow berjalan dibatalkan."
                        if cancelled > 0
                        else "Stop darurat aktif — tidak ada workflow yang sedang berjalan."
                    )
                    self._send_json(200, {"status": "success", "cancelled_runs": cancelled, "message": msg}, req_id, t0)
                    return

                if path == "/api/pick-folder":
                    self._send_json(200, state.pick_folder_dialog(), req_id, t0)
                    return

                if path == "/api/conversation-logs/clear":
                    if not body.get("confirm", False):
                        self._send_json(400, {"status": "confirmation_required", "message": "Konfirmasi diperlukan untuk membersihkan log percakapan."}, req_id, t0)
                        return
                    deleted = state.db.clear_conversation_logs()
                    self._send_json(200, {"status": "success", "deleted": deleted, "message": f"{deleted} baris log percakapan dibersihkan."}, req_id, t0)
                    return

                if path == "/api/storage/cleanup":
                    if not body.get("confirm", False):
                        self._send_json(400, {"status": "confirmation_required", "message": "Konfirmasi pembersihan diperlukan."}, req_id, t0)
                        return
                    action = str(body.get("action") or "")
                    if action == "prune_logs":
                        deleted = state.db.prune_old_logs(days=int(body.get("days", 30) or 30))
                        self._send_json(200, {"status": "success", "deleted_rows": deleted, "message": f"{deleted} baris log lama (>30 hari) dihapus."}, req_id, t0)
                        return
                    if action == "clean_screenshots":
                        res = clean_preview_screenshots(state.hub["output"], max_age_hours=int(body.get("max_age_hours", 24) or 0))
                        freed_kb = round(res["freed_bytes"] / 1024, 1)
                        self._send_json(200, {"status": "success", **res, "message": f"{res['deleted_files']} screenshot sementara dibersihkan ({freed_kb} KB bebas)."}, req_id, t0)
                        return
                    if action == "vacuum":
                        res = state.db.vacuum()
                        recl_kb = round(res["reclaimed_bytes"] / 1024, 1)
                        self._send_json(200, {"status": "success", **res, "message": f"SQLite dioptimasi (hemat {recl_kb} KB, ukuran akhir {round(res['after_bytes'] / 1024, 1)} KB)."}, req_id, t0)
                        return
                    self._send_json(400, {"status": "error", "message": f"Aksi cleanup tidak dikenal: {action}"}, req_id, t0)
                    return

                if path == "/api/settings":
                    from src.bridge.ws_bridge import validate_endpoint_url

                    bridge_status = None
                    if "mcp_endpoint" in body and str(body["mcp_endpoint"]).strip():
                        ep = str(body["mcp_endpoint"]).strip()
                        ok_url, err_url = validate_endpoint_url(ep)
                        if not ok_url:
                            self._send_json(400, {"status": "error", "message": err_url}, req_id, t0, err=err_url)
                            return
                        state.config["mcp_endpoint"] = ep
                        save_config(state.config_path, state.config)
                        state.db.set_setting("mcp_endpoint_dpapi", ep, is_secret=True)
                        bridge_status = state.bridge.start(ep)
                    if isinstance(body.get("enabled_namespaces"), list):
                        new_ns = [str(x) for x in body["enabled_namespaces"]]
                        state.config["enabled_namespaces"] = new_ns
                        save_config(state.config_path, state.config)
                        with state._server_lock:
                            state.server.config["enabled_namespaces"] = new_ns
                            state.server.register_tools()
                    if "llm_api_key" in body and str(body["llm_api_key"]).strip():
                        state.db.set_setting("llm_api_key", str(body["llm_api_key"]).strip(), is_secret=True)
                    if "llm_base_url" in body:
                        state.db.set_setting("llm_base_url", str(body["llm_base_url"]).strip())
                    if "llm_model" in body:
                        state.db.set_setting("llm_model", str(body["llm_model"]).strip())
                    if "automation_ai_mode" in body:
                        from src.desktop_app.automation_ai_executor import VALID_EXECUTOR_MODES

                        mode_val = str(body["automation_ai_mode"] or "auto").strip().lower()
                        if mode_val not in VALID_EXECUTOR_MODES:
                            mode_val = "auto"
                        state.db.set_setting("automation_ai_mode", mode_val)
                    if "automation_custom_cli" in body:
                        state.db.set_setting("automation_custom_cli", str(body["automation_custom_cli"] or "").strip())
                    if isinstance(body.get("folder_whitelist"), list):
                        cleaned = [str(p).strip() for p in body["folder_whitelist"] if str(p).strip()]
                        state.db.set_setting("folder_whitelist", cleaned)
                    if "minimize_to_tray" in body:
                        state.db.set_setting("minimize_to_tray", "1" if body["minimize_to_tray"] else "0")
                    if "autostart_enabled" in body:
                        py_exe = Path(sys.executable)
                        pyw_exe = py_exe.with_name("pythonw.exe")
                        runner_exe = str(pyw_exe if pyw_exe.is_file() else py_exe)
                        cmd = f'"{runner_exe}" "{Path(__file__).resolve().parents[2] / "main.py"}" app'
                        ok_auto, msg_auto = set_windows_autostart(bool(body["autostart_enabled"]), cmd)
                        if not ok_auto:
                            self._send_json(500, {"status": "error", "message": msg_auto}, req_id, t0, err=msg_auto)
                            return
                    mcp_ok, mcp_preview = state.get_mcp_endpoint_masked()
                    self._send_json(200, {
                        "status": "success",
                        "message": "Pengaturan disimpan & langsung aktif.",
                        "mcp_configured": mcp_ok,
                        "mcp_preview": mcp_preview,
                        "mcp_bridge": bridge_status if bridge_status is not None else state.bridge.status(),
                        "total_tools": len(state.server.tools),
                        "namespaces": state.server.namespace_counts(),
                    }, req_id, t0)
                    return

                if path == "/api/settings/delete-mcp":
                    if not body.get("confirm", False):
                        self._send_json(400, {"status": "confirmation_required", "message": "Konfirmasi hapus MCP diperlukan."}, req_id, t0)
                        return
                    state.bridge.stop()
                    clear_saved_mcp_endpoint(state.config_path, state.config, env_path=state.config_path.parent / ".env")
                    state.config["mcp_endpoint"] = ""
                    state.db.delete_setting("mcp_endpoint_dpapi")
                    self._send_json(200, {"status": "success", "message": "MCP Endpoint dihapus."}, req_id, t0)
                    return

                if path == "/api/worker/shutdown":
                    if not body.get("confirm", False):
                        self._send_json(400, {"status": "confirmation_required", "message": "Konfirmasi penghentian Worker diperlukan."}, req_id, t0)
                        return
                    self._send_json(200, {"status": "success", "message": "Worker sedang berhenti dengan bersih."}, req_id, t0)
                    threading.Timer(0.15, state._shutdown_event.set).start()
                    return

                if path == "/api/tools/call":
                    import asyncio

                    tool_name = str(body.get("name") or body.get("tool") or "").strip()
                    arguments = body.get("arguments")
                    if not isinstance(arguments, dict):
                        arguments = {}
                    if not tool_name:
                        self._send_json(400, {"status": "error", "message": "Field 'name' wajib diisi."}, req_id, t0)
                        return
                    try:
                        res = asyncio.run(state.server._execute_internal_tool(tool_name, arguments))
                    except ValueError as ve:
                        self._send_json(404, {"status": "error", "tool": tool_name, "message": str(ve)}, req_id, t0)
                        return
                    self._send_json(200, {"status": "success", "tool": tool_name, "result": res}, req_id, t0)
                    return

                if path == "/api/open-folder":
                    kind = str(body.get("kind") or "home")
                    target_map = {
                        "home": state.hub["home"],
                        "output": state.hub["output"],
                        "vault": state.hub["vault"],
                        "logs": state.hub["logs"],
                        "recordings": state.hub["recordings"],
                        "data": state.data_dir,
                    }
                    ok = open_in_file_manager(target_map.get(kind, state.hub["home"]))
                    self._send_json(200, {"status": "success" if ok else "error"}, req_id, t0)
                    return

                self._send_json(404, {"status": "error", "message": f"Endpoint tidak ditemukan: {path}"}, req_id, t0)
            except Exception as exc:
                self._send_json(400, {"status": "error", "message": str(exc)}, req_id, t0, err=str(exc))

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            req_id = str(self.headers.get("X-Request-Id") or "").strip() or new_id("req")
            t0 = time.perf_counter()
            if not self._check_auth():
                self._send_json(401, {"status": "error", "message": "Token sesi tidak valid."}, req_id, t0, err="unauthorized")
                return
            if path.startswith("/api/accounts/"):
                parts = path.split("/")
                if len(parts) < 4 or not parts[3]:
                    self._send_json(400, {"status": "error", "message": "ID akun tidak valid."}, req_id, t0)
                    return
                from src.utils.google_accounts import delete_account

                acc_id = parts[3]
                ok = delete_account(state.hub["output"], acc_id)
                self._send_json(
                    200 if ok else 404,
                    {
                        "status": "success" if ok else "error",
                        "deleted": acc_id,
                        "message": "Akun Google dihapus dari registry." if ok else "Akun tidak ditemukan.",
                    },
                    req_id,
                    t0,
                )
                return
            if path.startswith("/api/workflows/"):
                parts = path.split("/")
                if len(parts) < 4 or not parts[3]:
                    self._send_json(400, {"status": "error", "message": "ID workflow tidak valid."}, req_id, t0)
                    return
                wf_id = parts[3]
                ok = state.db.delete_workflow(wf_id)
                self._send_json(200 if ok else 404, {"status": "success" if ok else "error", "deleted": wf_id}, req_id, t0)
                return
            self._send_json(404, {"status": "error", "message": "Not found"}, req_id, t0)

    return _Handler


def start_desktop_api(state: DesktopAppState, *, port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    """Start local 127.0.0.1 API server on background thread and return (server, url)."""
    httpd = ThreadingHTTPServer(("127.0.0.1", port), _make_handler(state))
    actual_port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{actual_port}/"
