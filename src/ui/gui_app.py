"""Lightweight native tkinter GUI for XiaoDesk MCP PC Control."""

from __future__ import annotations

import asyncio
import json
import math
import queue
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, scrolledtext
from typing import Any

from src.bridge.ws_bridge import mask_endpoint_url, run_websocket_bridge
from src.constants.system import SystemConstants
from src.logging import get_logger
from src.mcp.mcp_server import ALL_NAMESPACES, McpServer
from src.utils.mcp_config import (
    clear_saved_mcp_endpoint,
    detect_endpoint_source,
    save_config as _save_config,
)
from src.utils.user_hub import ensure_user_hub, open_in_file_manager
from src.ui.web_dashboard import DashboardHandle

logger = get_logger("gui")

# Modern dark slate palette
BG = "#0F172A"
CARD = "#1E293B"
CARD_ALT = "#0B1220"
BORDER = "#334155"
TEXT = "#F8FAFC"
MUTED = "#94A3B8"
ACCENT = "#3B82F6"
ACCENT_HOVER = "#2563EB"
SUCCESS = "#22C55E"
SUCCESS_BG = "#052E16"
ERROR = "#EF4444"
ERROR_BG = "#450A0A"
CONNECTING = "#38BDF8"
AMBER = "#F59E0B"
BTN_MUTED = "#334155"
BTN_MUTED_HOVER = "#475569"

XIAOZHI_SYSTEM_PROMPT = (
    "Di awal tugas atau saat diminta melanjutkan pekerjaan, panggil memory.get_recent dulu "
    "agar tahu tanggal/waktu, konteks terakhir, kebiasaan user, dan pola gagal yang harus dihindari.\n"
    "Sebelum membuka situs atau aplikasi yang disebut user, cek skills.find jika ragu.\n"
    "Jika suatu cara gagal, jangan ulangi pola yang sama; gunakan alternatif "
    "(mis. ego.inspect_dom untuk tombol kecil di browser).\n"
    "Setelah tugas penting selesai, simpan ringkasan & langkah lanjut lewat memory.save_note "
    "(folder='sessions'), dan simpan SOP/hasil/kesalahan lewat skills.save "
    "(outcome='success'|'fail', failed_approaches='...').\n"
    "Jika user bertanya cara buka dashboard/log/settingan, panggil xiaodesk.help atau xiaodesk.open_panel; "
    "JANGAN pernah menjalankan xiaodesk delete atau mengubah config.json/.env — minta user melakukannya sendiri."
)

XIAOZHI_PROMPT_GUIDE = (
    "Silakan masuk ke xiaozhi.me, pilih Configure, lalu salin instruksi ini "
    "di konfigurasi Xiaozhi pada xiaozhi.me."
)

NAMESPACE_DESCRIPTIONS: dict[str, str] = {
    "desktop": "Kontrol desktop, mouse, keyboard, jendela, UIA (17)",
    "app": "Buka, tutup, scan, dan daftar aplikasi (4)",
    "volume": "Kontrol & cek volume speaker PC (3)",
    "dev": "Baca/tulis/edit file dan jalankan perintah (5)",
    "agent": "Task background anti-timeout ESP32 (7)",
    "skills": "Memori alias situs, SOP & rapor keberhasilan (5)",
    "memory": "Vault riwayat ala Obsidian, profil & auto-learn (5)",
    "xiaodesk": "Bantuan perintah, status & buka dashboard/folder (3)",
    "ego": "Otomasi browser lewat Ego Lite / CDP (11)",
    "cli_anything": "Wrapper aplikasi CLI-Anything (5)",
}


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


class StatusIndicatorCanvas(tk.Canvas):
    """Animated status icon: idle ring, loading arc spinner, drawn green checkmark, or red X."""

    def __init__(self, master: tk.Misc, size: int = 72, bg: str = CARD):
        super().__init__(
            master,
            width=size,
            height=size,
            bg=bg,
            highlightthickness=0,
            bd=0,
        )
        self.size = size
        self._state = "idle"
        self._angle = 0.0
        self._progress = 0.0
        self._anim_id: str | None = None
        self._draw_idle()

    def set_state(self, state: str) -> None:
        if self._state == state and state in ("idle", "connected", "error"):
            return
        self._cancel_anim()
        self._state = state
        self._progress = 0.0
        if state in ("connecting", "reconnecting"):
            self._tick_spinner()
        elif state == "connected":
            self._tick_checkmark()
        elif state == "error":
            self._tick_cross()
        else:
            self._draw_idle()

    def stop(self) -> None:
        self._cancel_anim()

    def _cancel_anim(self) -> None:
        if self._anim_id is not None:
            try:
                self.after_cancel(self._anim_id)
            except Exception:
                pass
            self._anim_id = None

    def _draw_idle(self) -> None:
        self.delete("all")
        s = self.size
        pad = 8
        self.create_oval(pad, pad, s - pad, s - pad, outline=BORDER, width=4)
        c = s / 2
        self.create_oval(c - 6, c - 6, c + 6, c + 6, fill=MUTED, outline="")

    def _tick_spinner(self) -> None:
        self.delete("all")
        s = self.size
        pad = 8
        color = CONNECTING if self._state == "connecting" else AMBER
        self.create_oval(pad, pad, s - pad, s - pad, outline="#1E3A5F" if self._state == "connecting" else "#451A03", width=5)
        self.create_arc(
            pad,
            pad,
            s - pad,
            s - pad,
            start=self._angle,
            extent=95,
            style=tk.ARC,
            outline=color,
            width=5,
        )
        # Subtle orbiting dot at leading edge
        r = (s - 2 * pad) / 2
        rad = math.radians(self._angle)
        cx = s / 2 + r * math.cos(rad)
        cy = s / 2 - r * math.sin(rad)
        self.create_oval(cx - 3.5, cy - 3.5, cx + 3.5, cy + 3.5, fill=color, outline="")

        self._angle = (self._angle - 10.5) % 360
        self._anim_id = self.after(20, self._tick_spinner)

    def _tick_checkmark(self) -> None:
        self.delete("all")
        s = self.size
        pad = 8
        p = min(1.0, self._progress)

        # Phase 1 (0 -> 0.55): sweep green circle + soft fill
        circle_p = min(1.0, p / 0.55)
        if circle_p > 0.1:
            self.create_oval(pad, pad, s - pad, s - pad, fill=SUCCESS_BG, outline="")
        self.create_arc(
            pad,
            pad,
            s - pad,
            s - pad,
            start=90,
            extent=-359.9 * circle_p,
            style=tk.ARC,
            outline=SUCCESS,
            width=4.5,
        )

        # Phase 2 (0.45 -> 1.0): draw checkmark stroke progressively
        if p > 0.45:
            check_p = min(1.0, (p - 0.45) / 0.55)
            x0, y0 = s * 0.29, s * 0.52
            x1, y1 = s * 0.44, s * 0.67
            x2, y2 = s * 0.72, s * 0.36
            if check_p <= 0.42:
                t = check_p / 0.42
                xm = x0 + (x1 - x0) * t
                ym = y0 + (y1 - y0) * t
                self.create_line(x0, y0, xm, ym, fill=SUCCESS, width=5, capstyle=tk.ROUND, joinstyle=tk.ROUND)
            else:
                t = (check_p - 0.42) / 0.58
                xm = x1 + (x2 - x1) * t
                ym = y1 + (y2 - y1) * t
                self.create_line(
                    x0, y0, x1, y1, xm, ym,
                    fill=SUCCESS,
                    width=5,
                    capstyle=tk.ROUND,
                    joinstyle=tk.ROUND,
                )

        if p < 1.0:
            self._progress += 0.055
            self._anim_id = self.after(16, self._tick_checkmark)
        else:
            self._anim_id = None

    def _tick_cross(self) -> None:
        self.delete("all")
        s = self.size
        pad = 8
        p = min(1.0, self._progress)

        circle_p = min(1.0, p / 0.5)
        if circle_p > 0.1:
            self.create_oval(pad, pad, s - pad, s - pad, fill=ERROR_BG, outline="")
        self.create_arc(
            pad,
            pad,
            s - pad,
            s - pad,
            start=90,
            extent=-359.9 * circle_p,
            style=tk.ARC,
            outline=ERROR,
            width=4.5,
        )

        if p > 0.45:
            xp = min(1.0, (p - 0.45) / 0.55)
            a0, a1 = s * 0.35, s * 0.65
            t1 = min(1.0, xp / 0.5)
            self.create_line(
                a0, a0, a0 + (a1 - a0) * t1, a0 + (a1 - a0) * t1,
                fill=ERROR, width=4.5, capstyle=tk.ROUND,
            )
            if xp > 0.5:
                t2 = (xp - 0.5) / 0.5
                self.create_line(
                    a1, a0, a1 - (a1 - a0) * t2, a0 + (a1 - a0) * t2,
                    fill=ERROR, width=4.5, capstyle=tk.ROUND,
                )

        if p < 1.0:
            self._progress += 0.07
            self._anim_id = self.after(16, self._tick_cross)
        else:
            self._anim_id = None


class BridgeWorker:
    """Runs the asyncio WebSocket MCP bridge cleanly on a background thread."""

    def __init__(self, server: McpServer, event_queue: queue.Queue[tuple[str, Any]]):
        self.server = server
        self.event_queue = event_queue
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._lock = threading.Lock()
        self._generation = 0

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self, endpoint_url: str, config: dict[str, Any]) -> int:
        self.stop(wait=True)
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._thread = threading.Thread(
                target=self._run,
                args=(gen, endpoint_url, dict(config)),
                daemon=True,
                name="xiaovox-ws-bridge",
            )
            self._thread.start()
            return gen

    def stop(self, *, wait: bool = False) -> None:
        with self._lock:
            loop = self._loop
            task = self._task
            thread = self._thread
        if loop is not None and task is not None and not task.done():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        if wait and thread is not None and thread.is_alive():
            thread.join(timeout=2.5)

    def _run(self, gen: int, endpoint_url: str, config: dict[str, Any]) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop

        def _on_status(state: str, message: str) -> None:
            self.event_queue.put(("status", (gen, state, message, endpoint_url)))

        try:
            task = loop.create_task(
                run_websocket_bridge(
                    self.server,
                    endpoint_url,
                    initial_backoff=float(config.get("reconnect_initial_seconds") or 1.0),
                    max_backoff=float(config.get("reconnect_max_seconds") or 30.0),
                    fail_fast_initial=True,
                    open_timeout=10.0,
                    verify_timeout=5.0,
                    verify_settle_seconds=0.35,
                    on_status=_on_status,
                )
            )
            with self._lock:
                self._task = task
            loop.run_until_complete(task)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.event_queue.put(("status", (gen, "error", str(exc), endpoint_url)))
        finally:
            pending = asyncio.all_tasks(loop)
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()
            with self._lock:
                if self._generation == gen:
                    self._loop = None
                    self._task = None
                    self._thread = None


class XiaoVoxGuiApp:
    """Main desktop GUI window for managing and monitoring Xiaozhi MCP connection."""

    def __init__(
        self,
        *,
        config_path: Path,
        config: dict[str, Any],
        server: McpServer,
        initial_endpoint: str = "",
    ):
        _enable_windows_dpi_awareness()
        self.config_path = config_path
        self.config = config
        self.server = server
        self._event_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._worker = BridgeWorker(self.server, self._event_queue)
        self._dashboard = DashboardHandle(self.config)
        self._show_secret = False
        self._active_gen = 0
        self._current_state = "idle"
        self._poll_id: str | None = None
        self._last_tool_text = "Belum ada"
        self._handshake_text = "Menunggu"

        self.server.set_event_callback(self._on_mcp_event)

        self.root = tk.Tk()
        self.root.title(f"{SystemConstants.APP_DISPLAY_NAME}")
        self.root.configure(bg=BG)
        self.root.geometry("620x610")
        self.root.minsize(560, 540)
        self._center_window(620, 610)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.endpoint_var = tk.StringVar(value=initial_endpoint)
        self.auto_connect_var = tk.BooleanVar(value=bool(self.config.get("auto_connect", True)))

        self._build_ui()
        self._poll_queue()

        self._append_log(f"Siap. {len(self.server.tools)} tool aktif di {len(self.server.namespace_counts())} namespace.")
        if initial_endpoint and self.auto_connect_var.get():
            self._append_log("Endpoint tersimpan ditemukan — mencoba menghubungkan otomatis...")
            self.root.after(200, self.connect_now)

    def _center_window(self, w: int, h: int) -> None:
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _on_mcp_event(self, event: str, data: dict[str, Any]) -> None:
        self._event_queue.put(("mcp", (event, data)))

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, bg=BG, padx=22, pady=18)
        outer.pack(fill=tk.BOTH, expand=True)

        # Header
        header = tk.Frame(outer, bg=BG)
        header.pack(fill=tk.X, pady=(0, 14))

        title_col = tk.Frame(header, bg=BG)
        title_col.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Label(
            title_col,
            text="XiaoDesk",
            font=("Segoe UI", 17, "bold"),
            fg=TEXT,
            bg=BG,
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            title_col,
            text="Hubungkan Xiaozhi ESP32 ke kontrol PC ini melalui MCP Endpoint",
            font=("Segoe UI", 9),
            fg=MUTED,
            bg=BG,
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        self.badge_label = tk.Label(
            header,
            text=f"{len(self.server.tools)} tool aktif",
            font=("Segoe UI", 9, "bold"),
            fg=CONNECTING,
            bg="#0C4A6E",
            padx=10,
            pady=5,
        )
        self.badge_label.pack(side=tk.RIGHT, anchor="n")

        # Hero Status Card
        status_card = tk.Frame(
            outer,
            bg=CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=20,
            pady=16,
        )
        status_card.pack(fill=tk.X, pady=(0, 12))
        self.status_card = status_card

        self.indicator = StatusIndicatorCanvas(status_card, size=72, bg=CARD)
        self.indicator.pack(pady=(0, 8))

        self.status_title = tk.Label(
            status_card,
            text="Belum Terhubung",
            font=("Segoe UI", 13, "bold"),
            fg=TEXT,
            bg=CARD,
        )
        self.status_title.pack()

        self.status_detail = tk.Label(
            status_card,
            text="Masukkan URL MCP Endpoint dari console Xiaozhi lalu klik Simpan & Hubungkan.",
            font=("Segoe UI", 9),
            fg=MUTED,
            bg=CARD,
            wraplength=490,
            justify=tk.CENTER,
        )
        self.status_detail.pack(pady=(4, 0))

        # Endpoint Input Card
        input_card = tk.Frame(
            outer,
            bg=CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=18,
            pady=14,
        )
        input_card.pack(fill=tk.X, pady=(0, 12))

        tk.Label(
            input_card,
            text="URL MCP Endpoint Xiaozhi",
            font=("Segoe UI", 9, "bold"),
            fg=TEXT,
            bg=CARD,
            anchor="w",
        ).pack(fill=tk.X)
        tk.Label(
            input_card,
            text="Contoh: wss://api.xiaozhi.me/mcp/?token=TOKEN_KAMU",
            font=("Segoe UI", 8),
            fg=MUTED,
            bg=CARD,
            anchor="w",
        ).pack(fill=tk.X, pady=(1, 6))

        entry_row = tk.Frame(input_card, bg=CARD)
        entry_row.pack(fill=tk.X)

        self.entry_border = tk.Frame(
            entry_row,
            bg=BORDER,
            padx=1,
            pady=1,
        )
        self.entry_border.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.endpoint_entry = tk.Entry(
            self.entry_border,
            textvariable=self.endpoint_var,
            show="•",
            font=("Consolas", 10),
            fg=TEXT,
            bg=CARD_ALT,
            insertbackground=TEXT,
            relief=tk.FLAT,
            bd=0,
        )
        self.endpoint_entry.pack(fill=tk.X, ipady=7, padx=6)
        self.endpoint_entry.bind("<Return>", lambda _e: self.connect_now())
        self.endpoint_entry.bind("<KeyRelease>", self._on_entry_edit)

        self.toggle_btn = tk.Button(
            entry_row,
            text="Lihat",
            command=self._toggle_secret,
            font=("Segoe UI", 9),
            fg=TEXT,
            bg=BTN_MUTED,
            activebackground=BTN_MUTED_HOVER,
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=12,
            pady=7,
            cursor="hand2",
        )
        self.toggle_btn.pack(side=tk.LEFT, padx=(8, 0))

        # Action row
        btn_row = tk.Frame(input_card, bg=CARD)
        btn_row.pack(fill=tk.X, pady=(12, 0))

        self.connect_btn = tk.Button(
            btn_row,
            text="Simpan & Hubungkan",
            command=self.connect_now,
            font=("Segoe UI", 10, "bold"),
            fg=TEXT,
            bg=ACCENT,
            activebackground=ACCENT_HOVER,
            activeforeground=TEXT,
            disabledforeground="#CBD5E1",
            relief=tk.FLAT,
            bd=0,
            padx=18,
            pady=8,
            cursor="hand2",
        )
        self.connect_btn.pack(side=tk.LEFT)

        self.disconnect_btn = tk.Button(
            btn_row,
            text="Putuskan",
            command=self.disconnect_now,
            font=("Segoe UI", 9),
            fg=TEXT,
            bg=BTN_MUTED,
            activebackground=BTN_MUTED_HOVER,
            activeforeground=TEXT,
            disabledforeground=MUTED,
            relief=tk.FLAT,
            bd=0,
            padx=14,
            pady=8,
            state=tk.DISABLED,
            cursor="hand2",
        )
        self.disconnect_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.delete_mcp_btn = tk.Button(
            btn_row,
            text="Hapus MCP",
            command=self.delete_mcp_now,
            font=("Segoe UI", 9),
            fg="#FECACA",
            bg="#7F1D1D",
            activebackground="#991B1B",
            activeforeground=TEXT,
            disabledforeground=MUTED,
            relief=tk.FLAT,
            bd=0,
            padx=12,
            pady=8,
            state=tk.NORMAL if self._has_saved_endpoint() else tk.DISABLED,
            cursor="hand2",
        )
        self.delete_mcp_btn.pack(side=tk.LEFT, padx=(8, 0))

        auto_chk = tk.Checkbutton(
            btn_row,
            text="Auto-connect",
            variable=self.auto_connect_var,
            command=self._save_auto_connect_pref,
            font=("Segoe UI", 9),
            fg=MUTED,
            bg=CARD,
            selectcolor=CARD_ALT,
            activebackground=CARD,
            activeforeground=TEXT,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        auto_chk.pack(side=tk.RIGHT)

        # Mini info strip
        info_strip = tk.Frame(outer, bg=BG)
        info_strip.pack(fill=tk.X, pady=(0, 8))

        self.handshake_label = tk.Label(
            info_strip,
            text=f"Handshake MCP: {self._handshake_text}",
            font=("Segoe UI", 8),
            fg=MUTED,
            bg=BG,
        )
        self.handshake_label.pack(side=tk.LEFT)

        self.last_tool_label = tk.Label(
            info_strip,
            text=f"Tool terakhir: {self._last_tool_text}",
            font=("Segoe UI", 8),
            fg=MUTED,
            bg=BG,
        )
        self.last_tool_label.pack(side=tk.RIGHT)

        # Connected-only Xiaozhi instruction prompt card (hidden until verified connected)
        self.prompt_card = tk.Frame(
            outer,
            bg=SUCCESS_BG,
            highlightbackground=SUCCESS,
            highlightthickness=1,
            padx=14,
            pady=12,
        )
        prompt_header = tk.Frame(self.prompt_card, bg=SUCCESS_BG)
        prompt_header.pack(fill=tk.X, pady=(0, 6))
        tk.Label(
            prompt_header,
            text="Instruksi Konfigurasi Xiaozhi (xiaozhi.me)",
            font=("Segoe UI", 9, "bold"),
            fg="#BBF7D0",
            bg=SUCCESS_BG,
        ).pack(side=tk.LEFT)
        tk.Button(
            prompt_header,
            text="Tutup",
            command=self._hide_prompt_card,
            font=("Segoe UI", 8),
            fg="#CBD5E1",
            bg="#14532D",
            activebackground="#166534",
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=8,
            pady=2,
            cursor="hand2",
        ).pack(side=tk.RIGHT)

        self.prompt_text_box = tk.Text(
            self.prompt_card,
            height=6,
            font=("Consolas", 8),
            fg=TEXT,
            bg=CARD_ALT,
            insertbackground=TEXT,
            relief=tk.FLAT,
            bd=0,
            wrap=tk.WORD,
            padx=8,
            pady=6,
        )
        self.prompt_text_box.insert("1.0", XIAOZHI_SYSTEM_PROMPT)
        self.prompt_text_box.configure(state=tk.DISABLED)
        self.prompt_text_box.pack(fill=tk.X)

        self.prompt_guide_label = tk.Label(
            self.prompt_card,
            text=XIAOZHI_PROMPT_GUIDE,
            font=("Segoe UI", 9),
            fg="#DCFCE7",
            bg=SUCCESS_BG,
            wraplength=540,
            justify=tk.LEFT,
            anchor="w",
        )
        self.prompt_guide_label.pack(fill=tk.X, pady=(8, 8))

        prompt_btn_row = tk.Frame(self.prompt_card, bg=SUCCESS_BG)
        prompt_btn_row.pack(fill=tk.X)
        self.copy_prompt_btn = tk.Button(
            prompt_btn_row,
            text="Salin Instruksi",
            command=self.copy_prompt_to_clipboard,
            font=("Segoe UI", 9, "bold"),
            fg=TEXT,
            bg="#16A34A",
            activebackground="#15803D",
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=14,
            pady=5,
            cursor="hand2",
        )
        self.copy_prompt_btn.pack(side=tk.LEFT)
        tk.Button(
            prompt_btn_row,
            text="Buka xiaozhi.me",
            command=lambda: webbrowser.open("https://xiaozhi.me"),
            font=("Segoe UI", 9),
            fg=TEXT,
            bg="#14532D",
            activebackground="#166534",
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=12,
            pady=5,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(8, 0))

        # Activity Log Card
        log_card = tk.Frame(
            outer,
            bg=CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        log_card.pack(fill=tk.BOTH, expand=True)
        self.log_card = log_card

        log_header = tk.Frame(log_card, bg=CARD)
        log_header.pack(fill=tk.X, pady=(0, 6))
        tk.Label(
            log_header,
            text="Log Aktivitas",
            font=("Segoe UI", 9, "bold"),
            fg=TEXT,
            bg=CARD,
        ).pack(side=tk.LEFT)

        tk.Button(
            log_header,
            text="Hapus Log",
            command=self._clear_log,
            font=("Segoe UI", 8),
            fg=MUTED,
            bg=CARD_ALT,
            activebackground=BTN_MUTED,
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
        ).pack(side=tk.RIGHT)

        self.copy_log_btn = tk.Button(
            log_header,
            text="Salin Log",
            command=self.copy_log_to_clipboard,
            font=("Segoe UI", 8),
            fg=TEXT,
            bg=BTN_MUTED,
            activebackground=BTN_MUTED_HOVER,
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=8,
            pady=3,
            cursor="hand2",
        )
        self.copy_log_btn.pack(side=tk.RIGHT, padx=(0, 6))

        util_bar = tk.Frame(log_card, bg=CARD)
        util_bar.pack(fill=tk.X, pady=(0, 8))

        tk.Button(
            util_bar,
            text="Dashboard",
            command=self._open_dashboard,
            font=("Segoe UI", 8, "bold"),
            fg="#BFDBFE",
            bg="#1E3A8A",
            activebackground="#1D4ED8",
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side=tk.LEFT)

        tk.Button(
            util_bar,
            text="Buka Folder",
            command=self._open_user_hub,
            font=("Segoe UI", 8),
            fg=TEXT,
            bg=BTN_MUTED,
            activebackground=BTN_MUTED_HOVER,
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(6, 0))

        tk.Button(
            util_bar,
            text="Instruksi",
            command=self._show_prompt_card,
            font=("Segoe UI", 8),
            fg=TEXT,
            bg=BTN_MUTED,
            activebackground=BTN_MUTED_HOVER,
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(6, 0))

        tk.Button(
            util_bar,
            text="Pengaturan Tool",
            command=self._open_tools_dialog,
            font=("Segoe UI", 8),
            fg=TEXT,
            bg=BTN_MUTED,
            activebackground=BTN_MUTED_HOVER,
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(6, 0))

        self.log_box = scrolledtext.ScrolledText(
            log_card,
            height=7,
            font=("Consolas", 8),
            fg="#CBD5E1",
            bg=CARD_ALT,
            insertbackground=TEXT,
            relief=tk.FLAT,
            bd=0,
            wrap=tk.WORD,
            state=tk.DISABLED,
        )
        self.log_box.pack(fill=tk.BOTH, expand=True)

    def _toggle_secret(self) -> None:
        self._show_secret = not self._show_secret
        self.endpoint_entry.configure(show="" if self._show_secret else "•")
        self.toggle_btn.configure(text="Sembunyikan" if self._show_secret else "Lihat")

    def _on_entry_edit(self, _event: tk.Event[Any] | None = None) -> None:
        if self._current_state == "error":
            self.entry_border.configure(bg=BORDER)

    def _save_auto_connect_pref(self) -> None:
        self.config["auto_connect"] = bool(self.auto_connect_var.get())
        try:
            _save_config(self.config_path, self.config)
        except Exception as exc:
            self._append_log(f"Gagal menyimpan preferensi auto-connect: {exc}")

    def _append_log(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.insert(tk.END, f"[{ts}] {message}\n")
        self.log_box.see(tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def _show_prompt_card(self) -> None:
        if not self.prompt_card.winfo_manager():
            self.prompt_card.pack(fill=tk.X, pady=(0, 12), before=self.log_card)
            self.root.update_idletasks()
            target_h = min(820, max(760, self.root.winfo_reqheight() + 12), max(560, self.root.winfo_screenheight() - 70))
            w = max(620, self.root.winfo_width())
            if self.root.winfo_height() < target_h:
                self._center_window(w, target_h)

    def _hide_prompt_card(self) -> None:
        if self.prompt_card.winfo_manager():
            self.prompt_card.pack_forget()

    def copy_prompt_to_clipboard(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(XIAOZHI_SYSTEM_PROMPT)
        self.root.update_idletasks()
        self.copy_prompt_btn.configure(text="Tersalin ✓")
        self._append_log("Instruksi Xiaozhi disalin ke clipboard.")
        self.root.after(1800, lambda: self.copy_prompt_btn.configure(text="Salin Instruksi") if self.copy_prompt_btn.winfo_exists() else None)

    def copy_log_to_clipboard(self) -> None:
        text = self.log_box.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()
        self.copy_log_btn.configure(text="Tersalin ✓")
        self.root.after(1800, lambda: self.copy_log_btn.configure(text="Salin Log") if self.copy_log_btn.winfo_exists() else None)

    def _open_user_hub(self) -> None:
        hub = ensure_user_hub(self.config)
        open_in_file_manager(hub["home"])
        self._append_log(f"Membuka folder data: {hub['home']}")

    def _open_dashboard(self) -> None:
        url = self._dashboard.ensure_started()
        webbrowser.open(url)
        self._append_log(f"Dashboard lokal dibuka di: {url}")

    def _clear_log(self) -> None:
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.delete("1.0", tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def _apply_state(self, state: str, detail: str = "") -> None:
        self._current_state = state
        self.indicator.set_state(state)

        if state == "idle":
            self.status_card.configure(highlightbackground=BORDER)
            self.entry_border.configure(bg=BORDER)
            self.status_title.configure(text="Belum Terhubung", fg=TEXT)
            self.status_detail.configure(
                text=detail or "Masukkan URL MCP Endpoint dari console Xiaozhi lalu klik Simpan & Hubungkan.",
                fg=MUTED,
            )
            self.connect_btn.configure(text="Simpan & Hubungkan", state=tk.NORMAL, bg=ACCENT)
            self.disconnect_btn.configure(state=tk.DISABLED)
            self._handshake_text = "Menunggu"
            self._hide_prompt_card()
        elif state == "connecting":
            self.status_card.configure(highlightbackground=CONNECTING)
            self.entry_border.configure(bg=CONNECTING)
            self.status_title.configure(text="Menghubungkan ke Server...", fg=CONNECTING)
            self.status_detail.configure(
                text=detail or "Memverifikasi koneksi WebSocket & ping server MCP Xiaozhi...",
                fg=MUTED,
            )
            self.connect_btn.configure(text="Menghubungkan...", state=tk.DISABLED, bg="#1D4ED8")
            self.disconnect_btn.configure(state=tk.NORMAL)
            self._handshake_text = "Memverifikasi..."
        elif state == "connected":
            self.status_card.configure(highlightbackground=SUCCESS)
            self.entry_border.configure(bg=SUCCESS)
            self.status_title.configure(text="Berhasil Terhubung ke Server", fg=SUCCESS)
            self.status_detail.configure(
                text=detail or f"Koneksi aktif & terverifikasi. {len(self.server.tools)} tool siap dipakai Xiaozhi ESP32.",
                fg="#BBF7D0",
            )
            self.connect_btn.configure(text="Hubungkan Ulang", state=tk.NORMAL, bg=ACCENT)
            self.disconnect_btn.configure(state=tk.NORMAL)
            self._handshake_text = "WebSocket OK"
            self._show_prompt_card()
        elif state == "reconnecting":
            self.status_card.configure(highlightbackground=AMBER)
            self.entry_border.configure(bg=AMBER)
            self.status_title.configure(text="Menghubungkan Ulang...", fg=AMBER)
            self.status_detail.configure(
                text=detail or "Koneksi terputus sementara. Mencoba menyambung kembali...",
                fg="#FDE68A",
            )
            self.connect_btn.configure(text="Hubungkan Ulang", state=tk.NORMAL, bg=ACCENT)
            self.disconnect_btn.configure(state=tk.NORMAL)
            self._handshake_text = "Putus sementara"
        elif state == "error":
            self.status_card.configure(highlightbackground=ERROR)
            self.entry_border.configure(bg=ERROR)
            self.status_title.configure(text="Gagal Terhubung — Masukkan Ulang", fg=ERROR)
            self.status_detail.configure(
                text=detail or "Koneksi ke server MCP gagal. Silakan periksa & masukkan ulang URL MCP Endpoint.",
                fg="#FECACA",
            )
            self.connect_btn.configure(text="Simpan & Hubungkan", state=tk.NORMAL, bg=ACCENT)
            self.disconnect_btn.configure(state=tk.DISABLED)
            self._handshake_text = "Gagal"
            self._hide_prompt_card()
            self.endpoint_entry.focus_set()
            self.endpoint_entry.selection_range(0, tk.END)

        self.handshake_label.configure(text=f"Handshake MCP: {self._handshake_text}")

    def connect_now(self) -> None:
        endpoint = self.endpoint_var.get().strip()
        self.endpoint_var.set(endpoint)
        self._apply_state("connecting", f"Menghubungkan & memverifikasi {mask_endpoint_url(endpoint) if endpoint else '...'}")
        self._append_log(f"Mencoba menghubungkan ke {mask_endpoint_url(endpoint) if endpoint else '(kosong)'}...")
        self._active_gen = self._worker.start(endpoint, self.config)

    def disconnect_now(self) -> None:
        self._append_log("Memutuskan koneksi atas permintaan pengguna...")
        self._worker.stop(wait=False)
        self._active_gen += 1
        self._apply_state("idle", "Koneksi diputuskan. Klik Simpan & Hubungkan kapan saja untuk menyambung lagi.")

    def _has_saved_endpoint(self) -> bool:
        env_path = self.config_path.parent / ".env"
        val, _ = detect_endpoint_source(None, self.config, env_path=env_path)
        return bool(val)

    def _refresh_delete_btn(self) -> None:
        self.delete_mcp_btn.configure(state=tk.NORMAL if self._has_saved_endpoint() else tk.DISABLED)

    def delete_mcp_now(self, *, confirm: bool = True) -> bool:
        if confirm:
            ok = messagebox.askyesno(
                "Hapus MCP Endpoint",
                "Hapus URL MCP Endpoint yang tersimpan?\n\n"
                "Setelah dihapus, menjalankan 'xiaodesk start' akan membuka GUI lagi untuk memasukkan MCP baru.",
                parent=self.root,
            )
            if not ok:
                return False
        self._worker.stop(wait=False)
        self._active_gen += 1
        env_path = self.config_path.parent / ".env"
        cleared = clear_saved_mcp_endpoint(self.config_path, self.config, env_path=env_path)
        self.endpoint_var.set("")
        self._refresh_delete_btn()
        if cleared:
            self._append_log(f"MCP Endpoint dihapus dari: {', '.join(cleared)}.")
        else:
            self._append_log("Tidak ada MCP Endpoint tersimpan yang perlu dihapus.")
        self._apply_state(
            "idle",
            "MCP Endpoint berhasil dihapus. Masukkan URL baru, atau tutup — saat 'xiaodesk start' lagi GUI akan muncul.",
        )
        return True

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self._event_queue.get_nowait()
                if kind == "status":
                    gen, state, message, endpoint_url = payload
                    if gen != self._active_gen:
                        continue
                    self._handle_status_event(state, message, endpoint_url)
                elif kind == "mcp":
                    event, data = payload
                    self._handle_mcp_event(event, data)
        except queue.Empty:
            pass
        self._poll_id = self.root.after(40, self._poll_queue)

    def _handle_status_event(self, state: str, message: str, endpoint_url: str) -> None:
        if state == "connected":
            self.config["mcp_endpoint"] = endpoint_url
            self.config["auto_connect"] = bool(self.auto_connect_var.get())
            try:
                _save_config(self.config_path, self.config)
                self._append_log(f"Tersimpan & terverifikasi: {mask_endpoint_url(endpoint_url)}")
            except Exception as exc:
                self._append_log(f"Terhubung, tetapi gagal menulis config.json: {exc}")
            self._refresh_delete_btn()
            self._apply_state("connected", message)
        elif state == "error":
            self._append_log(f"GAGAL: {message}")
            self._apply_state("error", message)
        elif state == "reconnecting":
            self._append_log(message)
            self._apply_state("reconnecting", message)
        elif state == "connecting":
            self._apply_state("connecting", message)
        elif state == "disconnected":
            self._apply_state("idle", message)

    def _handle_mcp_event(self, event: str, data: dict[str, Any]) -> None:
        if event == "initialize":
            self._handshake_text = "ESP32 Siap ✓"
            self.handshake_label.configure(text=f"Handshake MCP: {self._handshake_text}")
            self._append_log("Server Xiaozhi menyelesaikan initialize MCP.")
        elif event == "tool_call":
            tool = str(data.get("tool") or "?")
            ms = int(data.get("duration_ms") or 0)
            ok = bool(data.get("success"))
            mark = "✓" if ok else "✗"
            self._last_tool_text = f"{tool} ({ms} ms {mark})"
            self.last_tool_label.configure(text=f"Tool terakhir: {self._last_tool_text}")
            if ok:
                self._append_log(f"Tool dijalankan: {tool} ({ms} ms)")
            else:
                self._append_log(f"Tool gagal: {tool} ({ms} ms) — {data.get('error', '')}")

    def _open_tools_dialog(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Pengaturan Tool MCP")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.geometry("460x390")
        dlg.resizable(False, False)

        wrap = tk.Frame(dlg, bg=BG, padx=18, pady=16)
        wrap.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            wrap,
            text="Pilih Namespace Tool Aktif",
            font=("Segoe UI", 12, "bold"),
            fg=TEXT,
            bg=BG,
            anchor="w",
        ).pack(fill=tk.X)
        tk.Label(
            wrap,
            text="Nonaktifkan modul yang tidak dibutuhkan agar daftar tool lebih ringan.",
            font=("Segoe UI", 8),
            fg=MUTED,
            bg=BG,
            anchor="w",
        ).pack(fill=tk.X, pady=(2, 10))

        current = set(self.config.get("enabled_namespaces") or ALL_NAMESPACES)
        vars_map: dict[str, tk.BooleanVar] = {}

        list_frame = tk.Frame(wrap, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10)
        list_frame.pack(fill=tk.BOTH, expand=True)

        for ns in ALL_NAMESPACES:
            var = tk.BooleanVar(value=ns in current)
            vars_map[ns] = var
            tk.Checkbutton(
                list_frame,
                text=f"{ns}  —  {NAMESPACE_DESCRIPTIONS.get(ns, '')}",
                variable=var,
                font=("Segoe UI", 9),
                fg=TEXT,
                bg=CARD,
                selectcolor=CARD_ALT,
                activebackground=CARD,
                activeforeground=TEXT,
                anchor="w",
                bd=0,
                highlightthickness=0,
                cursor="hand2",
            ).pack(fill=tk.X, pady=2)

        btn_bar = tk.Frame(wrap, bg=BG)
        btn_bar.pack(fill=tk.X, pady=(12, 0))

        def _apply() -> None:
            chosen = [ns for ns in ALL_NAMESPACES if vars_map[ns].get()]
            self.config["enabled_namespaces"] = chosen
            try:
                _save_config(self.config_path, self.config)
            except Exception as exc:
                self._append_log(f"Gagal menyimpan pengaturan tool: {exc}")
            self.server.config = self.config
            self.server.register_tools()
            self.badge_label.configure(text=f"{len(self.server.tools)} tool aktif")
            self._append_log(f"Daftar tool diperbarui: {len(self.server.tools)} tool aktif.")
            dlg.destroy()

        tk.Button(
            btn_bar,
            text="Simpan",
            command=_apply,
            font=("Segoe UI", 9, "bold"),
            fg=TEXT,
            bg=ACCENT,
            activebackground=ACCENT_HOVER,
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=16,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.RIGHT)
        tk.Button(
            btn_bar,
            text="Batal",
            command=dlg.destroy,
            font=("Segoe UI", 9),
            fg=TEXT,
            bg=BTN_MUTED,
            activebackground=BTN_MUTED_HOVER,
            activeforeground=TEXT,
            relief=tk.FLAT,
            bd=0,
            padx=14,
            pady=6,
            cursor="hand2",
        ).pack(side=tk.RIGHT, padx=(0, 8))

    def _on_close(self) -> None:
        if self._poll_id is not None:
            try:
                self.root.after_cancel(self._poll_id)
            except Exception:
                pass
            self._poll_id = None
        try:
            self.indicator.stop()
        except Exception:
            pass
        try:
            self._dashboard.stop()
        except Exception:
            pass
        self._worker.stop(wait=True)
        try:
            if self.root is not None:
                self.root.update_idletasks()
                self.root.destroy()
        except Exception:
            pass
        # Drop ALL tk/Tcl widget and Variable refs on the main thread so GC never finalizes them in worker threads.
        for attr, val in list(self.__dict__.items()):
            if isinstance(val, (tk.Misc, tk.Variable)):
                setattr(self, attr, None)
        self.root = None  # type: ignore[assignment]
        try:
            if getattr(tk, "_default_root", None) is not None:
                tk._default_root = None
        except Exception:
            pass
        import gc
        gc.collect()
        gc.collect()

    def run(self) -> int:
        self.root.mainloop()
        return 0


def launch_gui(
    *,
    config_path: Path,
    config: dict[str, Any],
    server: McpServer,
    initial_endpoint: str = "",
) -> int:
    app = XiaoVoxGuiApp(
        config_path=config_path,
        config=config,
        server=server,
        initial_endpoint=initial_endpoint,
    )
    return app.run()
