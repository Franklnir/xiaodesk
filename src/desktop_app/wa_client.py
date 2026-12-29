"""Python lifecycle client for the local Node.js Baileys output-only WhatsApp bridge."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from src.desktop_app.database import XiaoDeskDatabase

_BRIDGE_DIR = Path(__file__).resolve().parent / "wa_bridge"
_BRIDGE_SCRIPT = _BRIDGE_DIR / "bridge.mjs"
_SUBPROCESS_KW = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class WaBridgeClient:
    """Manages a single-number, output-only WhatsApp pairing bridge bound to 127.0.0.1."""

    def __init__(self, *, auth_dir: Path, db: XiaoDeskDatabase) -> None:
        self._auth_dir = Path(auth_dir).resolve()
        self._auth_dir.mkdir(parents=True, exist_ok=True)
        self._db = db
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._port = 0
        self._token = ""

    @property
    def auth_dir(self) -> Path:
        return self._auth_dir

    def is_available(self) -> tuple[bool, str]:
        if not shutil.which("node"):
            return False, "Node.js belum ditemukan di sistem."
        if not _BRIDGE_SCRIPT.is_file():
            return False, "File bridge.mjs tidak ditemukan."
        if not (_BRIDGE_DIR / "node_modules" / "@whiskeysockets" / "baileys").is_dir():
            return False, "Dependensi @whiskeysockets/baileys belum terpasang (jalankan npm install di wa_bridge)."
        return True, "Siap."

    def _ensure_process(self) -> tuple[bool, str]:
        ok, msg = self.is_available()
        if not ok:
            return False, msg
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True, "running"
            self._port = _find_free_port()
            self._token = secrets.token_hex(24)
            env = os.environ.copy()
            env["WA_BRIDGE_PORT"] = str(self._port)
            env["WA_BRIDGE_TOKEN"] = self._token
            env["WA_AUTH_DIR"] = str(self._auth_dir)
            self._proc = subprocess.Popen(
                ["node", str(_BRIDGE_SCRIPT)],
                cwd=str(_BRIDGE_DIR),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                **_SUBPROCESS_KW,
            )
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                err = (self._proc.stderr.read() if self._proc.stderr else "").strip()
                return False, f"WA bridge berhenti: {err[:300] or 'exit'}"
            try:
                self._http("GET", "/status", timeout=1.5)
                return True, "started"
            except Exception:
                time.sleep(0.25)
        return False, "Timeout menunggu WA bridge lokal siap."

    def _http(self, method: str, path: str, body: dict[str, Any] | None = None, *, timeout: float = 10.0) -> dict[str, Any]:
        if not self._port or not self._token:
            raise RuntimeError("WA bridge belum berjalan.")
        url = f"http://127.0.0.1:{self._port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
                raise RuntimeError(parsed.get("message") or raw) from exc
            except json.JSONDecodeError:
                raise RuntimeError(raw or str(exc)) from exc

    def status(self) -> dict[str, Any]:
        ok, msg = self.is_available()
        if not ok:
            return {
                "available": False,
                "status": "unavailable",
                "mode": "output_only_single_number",
                "phone": "",
                "qr_data_url": "",
                "pairing_code": "",
                "last_error": msg,
            }
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
        if not running:
            has_creds = (self._auth_dir / "creds.json").is_file()
            return {
                "available": True,
                "status": "disconnected",
                "mode": "output_only_single_number",
                "has_saved_session": has_creds,
                "phone": "",
                "qr_data_url": "",
                "pairing_code": "",
                "last_error": "",
            }
        try:
            res = self._http("GET", "/status", timeout=3.0)
            res["available"] = True
            return res
        except Exception as exc:
            return {
                "available": True,
                "status": "error",
                "mode": "output_only_single_number",
                "phone": "",
                "qr_data_url": "",
                "pairing_code": "",
                "last_error": str(exc),
            }

    def has_linked_session(self) -> bool:
        creds_p = self._auth_dir / "creds.json"
        if not creds_p.is_file():
            return False
        try:
            raw = json.loads(creds_p.read_text(encoding="utf-8"))
            return bool(raw.get("registered") or (raw.get("me") or {}).get("id"))
        except Exception:
            return False

    def auto_start_if_linked(self) -> None:
        """Silently reconnect an already-linked WhatsApp session in a background thread on app launch."""
        if not self.has_linked_session():
            return
        ok, _ = self.is_available()
        if not ok:
            return

        def _bg() -> None:
            ok_proc, _ = self._ensure_process()
            if not ok_proc:
                return
            try:
                self._http("POST", "/start", {"resume_only": True}, timeout=20.0)
            except Exception:
                pass

        threading.Thread(target=_bg, name="XiaoDeskWaAutoConnect", daemon=True).start()

    def start_pairing(self, *, phone: str = "") -> dict[str, Any]:
        ok, msg = self._ensure_process()
        if not ok:
            return {"status": "error", "message": msg}
        try:
            res = self._http("POST", "/start", {"phone": (phone or "").strip()}, timeout=25.0)
            res["available"] = True
            return res
        except Exception as exc:
            return {"status": "error", "message": str(exc), "available": True}

    def disconnect(self) -> dict[str, Any]:
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
        if running:
            try:
                res = self._http("POST", "/disconnect", {}, timeout=10.0)
                return res
            except Exception as exc:
                return {"status": "error", "message": str(exc)}
        try:
            shutil.rmtree(self._auth_dir, ignore_errors=True)
            self._auth_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return {"status": "disconnected", "phone": "", "qr_data_url": "", "pairing_code": ""}

    def send_output(
        self,
        *,
        caption: str = "",
        file_path: str = "",
        file_id: str = "",
        req_id: str = "",
        run_id: str = "",
    ) -> dict[str, Any]:
        st = self.status()
        if st.get("status") != "connected":
            err = "WhatsApp belum terhubung. Buka menu WhatsApp untuk pair dengan QR Code atau Pairing Code."
            wa_id = self._db.record_wa_delivery(
                kind="document" if file_path else "text",
                status="error",
                caption=caption,
                file_id=file_id,
                file_path=file_path,
                req_id=req_id,
                run_id=run_id,
                error=err,
            )
            return {"status": "error", "wa_id": wa_id, "message": err}
        try:
            res = self._http(
                "POST",
                "/send",
                {"caption": caption, "file_path": file_path},
                timeout=30.0,
            )
            wa_id = self._db.record_wa_delivery(
                kind=str(res.get("kind") or ("document" if file_path else "text")),
                status="sent",
                recipient_phone=str(res.get("phone") or st.get("phone") or ""),
                caption=caption,
                file_id=file_id,
                file_path=file_path,
                req_id=req_id,
                run_id=run_id,
            )
            return {"status": "success", "wa_id": wa_id, **res}
        except Exception as exc:
            wa_id = self._db.record_wa_delivery(
                kind="document" if file_path else "text",
                status="error",
                recipient_phone=str(st.get("phone") or ""),
                caption=caption,
                file_id=file_id,
                file_path=file_path,
                req_id=req_id,
                run_id=run_id,
                error=str(exc),
            )
            return {"status": "error", "wa_id": wa_id, "message": str(exc)}

    def shutdown(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        try:
            self._http("POST", "/shutdown", {}, timeout=2.0)
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        finally:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
