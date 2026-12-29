"""Real-time ESP32 & PC voice recording receiver (WebSocket + Opus/PCM), Cloudflare Named Tunnel, and STT."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from src.desktop_app.database import XiaoDeskDatabase
from src.desktop_app.security import constant_time_equal, mask_secret_preview, new_id

try:
    import websockets
    from websockets.asyncio.server import serve as ws_serve
except Exception:  # pragma: no cover
    websockets = None
    ws_serve = None


# ---------------------------------------------------------------------------
# Pure-Python RFC 7845 Ogg Opus Writer (zero external audio dependencies!)
# ---------------------------------------------------------------------------

def _build_ogg_crc_table() -> list[int]:
    table: list[int] = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            if r & 0x80000000:
                r = ((r << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            else:
                r = (r << 1) & 0xFFFFFFFF
        table.append(r)
    return table


_OGG_CRC_TABLE = _build_ogg_crc_table()


def _ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) ^ _OGG_CRC_TABLE[((crc >> 24) ^ b) & 0xFF]) & 0xFFFFFFFF
    return crc


class OggOpusWriter:
    """Streams raw Opus packets directly into a valid RFC 7845 .ogg container."""

    def __init__(
        self,
        path: Path,
        *,
        sample_rate: int = 16000,
        channels: int = 1,
        frame_duration_ms: int = 60,
    ) -> None:
        self.path = path
        self.sample_rate = int(sample_rate or 16000)
        self.channels = max(1, min(int(channels or 1), 2))
        self.frame_duration_ms = max(10, min(int(frame_duration_ms or 60), 120))
        # Opus granule position is always counted in 48 kHz samples
        self._samples_per_frame_48k = int(48000 * self.frame_duration_ms / 1000)
        self._serial = secrets.randbits(31) or 1
        self._seq = 0
        self._granule = 0
        self.packet_count = 0
        self._fh = open(path, "wb")
        self._write_headers()

    def _make_page(self, packet: bytes, *, header_type: int, granule: int) -> bytes:
        # Split packet into Ogg lacing segments (max 255 bytes each)
        segments: list[int] = []
        rem = len(packet)
        while rem >= 255:
            segments.append(255)
            rem -= 255
        segments.append(rem)
        seg_table = bytes(segments)
        header_no_crc = struct.pack(
            "<4sBBqIIIB",
            b"OggS",
            0,
            header_type,
            granule,
            self._serial,
            self._seq,
            0,
            len(segments),
        )
        self._seq += 1
        page_no_crc = header_no_crc + seg_table + packet
        crc = _ogg_crc(page_no_crc)
        return page_no_crc[:22] + struct.pack("<I", crc) + page_no_crc[26:]

    def _write_headers(self) -> None:
        # 1) OpusHead (BOS page, header_type = 0x02)
        pre_skip = 312
        opus_head = struct.pack(
            "<8sBBHIhB",
            b"OpusHead",
            1,
            self.channels,
            pre_skip,
            self.sample_rate,
            0,
            0,
        )
        self._fh.write(self._make_page(opus_head, header_type=0x02, granule=0))

        # 2) OpusTags
        vendor = b"XiaoDesk"
        opus_tags = b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0)
        self._fh.write(self._make_page(opus_tags, header_type=0x00, granule=0))
        self._fh.flush()

    def write_packet(self, opus_packet: bytes) -> None:
        if not opus_packet or self._fh.closed:
            return
        self._granule += self._samples_per_frame_48k
        self.packet_count += 1
        self._fh.write(self._make_page(opus_packet, header_type=0x00, granule=self._granule))
        if self.packet_count % 16 == 0:
            self._fh.flush()

    @property
    def duration_sec(self) -> float:
        return round(self._granule / 48000.0, 2)

    def close(self) -> float:
        if not self._fh.closed:
            # Write empty EOS page (header_type = 0x04) so players & ffmpeg see clean EOF
            try:
                self._fh.write(self._make_page(b"", header_type=0x04, granule=self._granule))
                self._fh.flush()
            except Exception:
                pass
            self._fh.close()
        return self.duration_sec


class PcmWavWriter:
    """Streams raw 16-bit signed LE PCM frames into a standard .wav file."""

    def __init__(self, path: Path, *, sample_rate: int = 16000, channels: int = 1) -> None:
        self.path = path
        self.sample_rate = int(sample_rate or 16000)
        self.channels = max(1, min(int(channels or 1), 2))
        self._wf = wave.open(str(path), "wb")
        self._wf.setnchannels(self.channels)
        self._wf.setsampwidth(2)
        self._wf.setframerate(self.sample_rate)
        self._bytes_written = 0

    def write_packet(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        self._wf.writeframes(pcm_bytes)
        self._bytes_written += len(pcm_bytes)

    @property
    def duration_sec(self) -> float:
        denom = max(1, self.sample_rate * self.channels * 2)
        return round(self._bytes_written / denom, 2)

    def close(self) -> float:
        dur = self.duration_sec
        try:
            self._wf.close()
        except Exception:
            pass
        return dur


# ---------------------------------------------------------------------------
# Helpers: LAN IP, cloudflared discovery, multipart HTTP upload for STT
# ---------------------------------------------------------------------------

def detect_lan_ip() -> str:
    """Best-effort local LAN IPv4 address for ESP32 on the same Wi-Fi."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def find_cloudflared_binary(data_dir: Path) -> str:
    """Locate cloudflared binary in XiaoDesk data/bin or system PATH."""
    candidates = [
        data_dir / "bin" / ("cloudflared.exe" if sys.platform == "win32" else "cloudflared"),
        Path(shutil.which("cloudflared") or "") if shutil.which("cloudflared") else None,
    ]
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        candidates.extend([
            Path(prog_files) / "cloudflared" / "cloudflared.exe",
            Path(local_app) / "Microsoft" / "WinGet" / "Links" / "cloudflared.exe",
        ])
    for cand in candidates:
        if cand and cand.is_file():
            return str(cand)
    return ""


def _build_multipart_form(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    file_bytes: bytes,
    content_type: str = "application/octet-stream",
) -> tuple[bytes, str]:
    boundary = f"----XiaoDeskBoundary{secrets.token_hex(12)}"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        chunks.append(f"{v}\r\n".encode("utf-8"))
    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode("utf-8")
    )
    chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


# ---------------------------------------------------------------------------
# Main RecordingService
# ---------------------------------------------------------------------------

_DEFAULT_PORT = 18765
_MAX_ACTIVE_SESSIONS = 2
_MAX_FRAME_BYTES = 16384
_MAX_DURATION_SEC = 4 * 3600  # 4 hours safety cap


class RecordingService:
    """Manages WebSocket audio streaming from ESP32, Cloudflare Tunnel, and STT transcription."""

    def __init__(self, *, db: XiaoDeskDatabase, recordings_dir: Path, data_dir: Path) -> None:
        self.db = db
        self.recordings_dir = Path(recordings_dir).resolve()
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir = Path(data_dir).resolve()

        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws_thread: threading.Thread | None = None
        self._ws_server: Any = None
        self._running = False
        self._ws_error = ""
        self._port = self._load_port()

        # Active ESP32 recording sessions
        self._active_sessions: dict[str, dict[str, Any]] = {}

        # Cloudflare tunnel subprocess state
        self._tunnel_proc: subprocess.Popen[str] | None = None
        self._tunnel_thread: threading.Thread | None = None
        self._tunnel_status = "stopped"  # stopped | starting | running | error
        self._tunnel_error = ""
        self._quick_tunnel_url = ""

        # Ensure persistent cryptographically-strong token exists (survives restart!)
        self._ensure_token()

    # --- Settings & Persistent Token ---

    def _load_port(self) -> int:
        raw = self.db.get_setting("rec_ws_port", str(_DEFAULT_PORT))
        try:
            p = int(raw)
            if 1024 <= p <= 65535:
                return p
        except Exception:
            pass
        return _DEFAULT_PORT

    def _ensure_token(self) -> str:
        tok = self.db.get_setting("rec_auth_token", "")
        if not tok or len(tok) < 16:
            tok = secrets.token_urlsafe(24)
            self.db.set_setting("rec_auth_token", tok, is_secret=True)
        return tok

    def get_auth_token(self) -> str:
        return self._ensure_token()

    def rotate_auth_token(self) -> str:
        tok = secrets.token_urlsafe(24)
        self.db.set_setting("rec_auth_token", tok, is_secret=True)
        return tok

    def get_config(self, *, include_token: bool = False) -> dict[str, Any]:
        token = self.get_auth_token()
        lan_ip = detect_lan_ip()
        port = self._port
        tunnel_mode = self.db.get_setting("rec_tunnel_mode", "lan")  # lan | named | quick
        tunnel_hostname = self.db.get_setting("rec_tunnel_hostname", "").strip().removeprefix("https://").removeprefix("http://").removeprefix("wss://").rstrip("/")
        tunnel_autostart = self.db.get_setting("rec_tunnel_autostart", "1") == "1"
        has_cf_token = bool(self.db.get_setting("rec_cf_tunnel_token", ""))

        stt_engine = self.db.get_setting("rec_stt_engine", "groq")  # groq | openai | faster_whisper
        stt_language = self.db.get_setting("rec_stt_language", "id")
        stt_auto = self.db.get_setting("rec_stt_auto", "0") == "1"
        stt_api_url = self.db.get_setting("rec_stt_api_url", "")
        stt_model = self.db.get_setting("rec_stt_model", "")
        has_stt_key = bool(self.db.get_setting("rec_stt_api_key", ""))

        lan_url = f"ws://{lan_ip}:{port}/ws/record?token={token}"
        lan_url_masked = f"ws://{lan_ip}:{port}/ws/record?token={mask_secret_preview(token)}"

        remote_url = ""
        remote_url_masked = ""
        if tunnel_mode == "named" and tunnel_hostname:
            remote_url = f"wss://{tunnel_hostname}/ws/record?token={token}"
            remote_url_masked = f"wss://{tunnel_hostname}/ws/record?token={mask_secret_preview(token)}"
        elif tunnel_mode == "quick" and self._quick_tunnel_url:
            host = self._quick_tunnel_url.removeprefix("https://").removeprefix("http://").rstrip("/")
            remote_url = f"wss://{host}/ws/record?token={token}"
            remote_url_masked = f"wss://{host}/ws/record?token={mask_secret_preview(token)}"

        cf_bin = find_cloudflared_binary(self.data_dir)
        return {
            "ws_running": self._running,
            "ws_port": port,
            "ws_error": self._ws_error,
            "lan_ip": lan_ip,
            "lan_url": lan_url if include_token else lan_url_masked,
            "lan_url_full": lan_url,
            "remote_url": remote_url if include_token else remote_url_masked,
            "remote_url_full": remote_url,
            "token_preview": mask_secret_preview(token),
            "tunnel_mode": tunnel_mode,
            "tunnel_hostname": tunnel_hostname,
            "tunnel_autostart": tunnel_autostart,
            "has_cf_token": has_cf_token,
            "tunnel_status": self._tunnel_status,
            "tunnel_error": self._tunnel_error,
            "quick_tunnel_url": self._quick_tunnel_url,
            "cloudflared_found": bool(cf_bin),
            "cloudflared_path": cf_bin,
            "stt_engine": stt_engine,
            "stt_language": stt_language,
            "stt_auto": stt_auto,
            "stt_api_url": stt_api_url,
            "stt_model": stt_model,
            "has_stt_key": has_stt_key,
            "recordings_dir": str(self.recordings_dir),
            "active_sessions": list(self._active_sessions.values()),
            "is_recording": bool(self._active_sessions),
        }

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        need_ws_restart = False
        need_tunnel_restart = False

        if "ws_port" in payload and payload["ws_port"] is not None:
            try:
                p = int(payload["ws_port"])
                if 1024 <= p <= 65535 and p != self._port:
                    self.db.set_setting("rec_ws_port", str(p))
                    self._port = p
                    need_ws_restart = True
            except Exception:
                pass

        if "tunnel_mode" in payload:
            mode = str(payload["tunnel_mode"] or "lan").strip().lower()
            if mode in ("lan", "named", "quick"):
                self.db.set_setting("rec_tunnel_mode", mode)
                need_tunnel_restart = True

        if "tunnel_hostname" in payload:
            host = str(payload["tunnel_hostname"] or "").strip()
            host = host.removeprefix("https://").removeprefix("http://").removeprefix("wss://").rstrip("/")
            self.db.set_setting("rec_tunnel_hostname", host)

        if "tunnel_autostart" in payload:
            self.db.set_setting("rec_tunnel_autostart", "1" if payload["tunnel_autostart"] else "0")

        if "cf_tunnel_token" in payload:
            cf_tok = str(payload["cf_tunnel_token"] or "").strip()
            if cf_tok:
                # Allow users to paste either raw token or full `cloudflared service install <token>` command
                if " " in cf_tok:
                    cf_tok = cf_tok.split()[-1].strip()
                self.db.set_setting("rec_cf_tunnel_token", cf_tok, is_secret=True)
                need_tunnel_restart = True
            elif payload.get("clear_cf_token"):
                self.db.set_setting("rec_cf_tunnel_token", "", is_secret=True)
                need_tunnel_restart = True

        if "stt_engine" in payload:
            eng = str(payload["stt_engine"] or "groq").strip().lower()
            if eng in ("groq", "openai", "faster_whisper"):
                self.db.set_setting("rec_stt_engine", eng)

        if "stt_language" in payload:
            lang = str(payload["stt_language"] or "id").strip().lower()
            if lang in ("id", "en", "auto"):
                self.db.set_setting("rec_stt_language", lang)

        if "stt_auto" in payload:
            self.db.set_setting("rec_stt_auto", "1" if payload["stt_auto"] else "0")

        if "stt_api_url" in payload:
            self.db.set_setting("rec_stt_api_url", str(payload["stt_api_url"] or "").strip())

        if "stt_model" in payload:
            self.db.set_setting("rec_stt_model", str(payload["stt_model"] or "").strip())

        if "stt_api_key" in payload:
            api_key = str(payload["stt_api_key"] or "").strip()
            if api_key:
                self.db.set_setting("rec_stt_api_key", api_key, is_secret=True)
            elif payload.get("clear_stt_key"):
                self.db.set_setting("rec_stt_api_key", "", is_secret=True)

        if need_ws_restart:
            self.stop_ws()
            self.start_ws()

        if need_tunnel_restart:
            self.stop_tunnel()
            mode = self.db.get_setting("rec_tunnel_mode", "lan")
            if mode in ("named", "quick") and self.db.get_setting("rec_tunnel_autostart", "1") == "1":
                self.start_tunnel()

        return self.get_config(include_token=True)

    # --- Lifecycle ---

    def start(self) -> None:
        self.start_ws()
        mode = self.db.get_setting("rec_tunnel_mode", "lan")
        autostart = self.db.get_setting("rec_tunnel_autostart", "1") == "1"
        if autostart and mode == "named" and self.db.get_setting("rec_cf_tunnel_token", ""):
            self.start_tunnel()
        elif autostart and mode == "quick" and find_cloudflared_binary(self.data_dir):
            self.start_tunnel()

    def stop(self) -> None:
        self.stop_tunnel()
        self.stop_ws()

    def start_ws(self) -> None:
        with self._lock:
            if self._running:
                return
            if ws_serve is None:
                self._ws_error = "Paket 'websockets' belum terpasang."
                return
            self._ws_error = ""
            self._ws_thread = threading.Thread(
                target=self._run_ws_loop,
                name="XiaoDesk-RecordingWS",
                daemon=True,
            )
            self._ws_thread.start()

    def stop_ws(self) -> None:
        with self._lock:
            loop = self._loop
            srv = self._ws_server
            self._running = False
        if loop and loop.is_running():
            try:
                if srv is not None:
                    loop.call_soon_threadsafe(srv.close)
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass

    def _run_ws_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve_ws())
        except Exception as exc:
            self._ws_error = str(exc)
            self._running = False
        finally:
            try:
                loop.close()
            except Exception:
                pass

    async def _serve_ws(self) -> None:
        async def _handler(websocket: Any) -> None:
            await self._handle_ws_connection(websocket)

        try:
            server = await ws_serve(
                _handler,
                "0.0.0.0",
                self._port,
                max_size=_MAX_FRAME_BYTES,
                ping_interval=20,
                ping_timeout=20,
            )
            self._ws_server = server
            self._running = True
            self._ws_error = ""
            await server.wait_closed()
        except Exception as exc:
            self._ws_error = f"Gagal membuka port {self._port}: {exc}"
            self._running = False

    def _extract_ws_token(self, websocket: Any) -> str:
        # 1) Authorization: Bearer <token> or X-Record-Token header
        headers = getattr(websocket, "request", None)
        hdrs = getattr(headers, "headers", None) if headers is not None else getattr(websocket, "request_headers", None)
        if hdrs is not None:
            auth = str(hdrs.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                return auth[7:].strip()
            x_tok = str(hdrs.get("X-Record-Token") or "").strip()
            if x_tok:
                return x_tok
        # 2) Query string ?token=<token>
        req_path = ""
        if headers is not None and hasattr(headers, "path"):
            req_path = str(headers.path)
        elif hasattr(websocket, "path"):
            req_path = str(websocket.path)
        if req_path:
            qs = parse_qs(urlparse(req_path).query)
            toks = qs.get("token") or qs.get("key") or []
            if toks:
                return str(toks[0]).strip()
        return ""

    async def _handle_ws_connection(self, websocket: Any) -> None:
        # Strict timing-safe auth check
        provided = self._extract_ws_token(websocket)
        expected = self.get_auth_token()
        if not provided or not constant_time_equal(provided, expected):
            await websocket.close(code=4001, reason="Unauthorized token")
            return

        with self._lock:
            if len(self._active_sessions) >= _MAX_ACTIVE_SESSIONS:
                await websocket.close(code=4009, reason="Too many active recordings")
                return

        rec_id = ""
        writer: OggOpusWriter | PcmWavWriter | None = None
        started_monotonic = 0.0
        file_path: Path | None = None

        try:
            async for message in websocket:
                if isinstance(message, str):
                    try:
                        data = json.loads(message)
                    except Exception:
                        continue
                    msg_type = str(data.get("type") or "").strip().lower()

                    if msg_type == "ping":
                        await websocket.send(json.dumps({"type": "pong"}))
                        continue

                    if msg_type in ("record_start", "start"):
                        # Close previous writer on same socket if any
                        if writer is not None and rec_id and file_path is not None:
                            self._finalize_session(rec_id, writer, file_path)
                            writer = None

                        fmt = str(data.get("format") or "opus").strip().lower()
                        sample_rate = int(data.get("sample_rate") or 16000)
                        channels = int(data.get("channels") or 1)
                        frame_ms = int(data.get("frame_duration") or 60)
                        device_id = str(data.get("device_id") or "xiaozhi-esp32").strip()[:64]

                        num = self.db.next_recording_number()
                        title = str(data.get("title") or "").strip() or f"Rekaman {num}"
                        ts = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S")
                        ext = "wav" if fmt == "pcm" else "ogg"
                        rec_id = new_id("rec")
                        file_path = self.recordings_dir / f"rekaman_{num:03d}_{ts}_{rec_id}.{ext}"

                        if ext == "wav":
                            writer = PcmWavWriter(file_path, sample_rate=sample_rate, channels=channels)
                        else:
                            writer = OggOpusWriter(
                                file_path,
                                sample_rate=sample_rate,
                                channels=channels,
                                frame_duration_ms=frame_ms,
                            )

                        self.db.create_recording(
                            rec_id=rec_id,
                            title=title,
                            source="esp32",
                            device_id=device_id,
                            file_path=str(file_path),
                            audio_format=ext,
                        )
                        started_monotonic = time.monotonic()
                        with self._lock:
                            self._active_sessions[rec_id] = {
                                "rec_id": rec_id,
                                "title": title,
                                "device_id": device_id,
                                "started_at": time.time(),
                                "format": ext,
                            }

                        await websocket.send(
                            json.dumps({
                                "type": "record_ack",
                                "rec_id": rec_id,
                                "title": title,
                                "status": "recording",
                            })
                        )

                    elif msg_type in ("record_stop", "stop"):
                        if writer is not None and rec_id and file_path is not None:
                            dur = self._finalize_session(rec_id, writer, file_path)
                            await websocket.send(
                                json.dumps({
                                    "type": "record_saved",
                                    "rec_id": rec_id,
                                    "duration_sec": dur,
                                    "status": "saved",
                                })
                            )
                            writer = None
                            rec_id = ""
                            file_path = None

                elif isinstance(message, (bytes, bytearray)):
                    # Auto-start an Opus session if device starts streaming binary immediately
                    if writer is None:
                        num = self.db.next_recording_number()
                        title = f"Rekaman {num}"
                        ts = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S")
                        rec_id = new_id("rec")
                        file_path = self.recordings_dir / f"rekaman_{num:03d}_{ts}_{rec_id}.ogg"
                        writer = OggOpusWriter(file_path, sample_rate=16000, channels=1, frame_duration_ms=60)
                        self.db.create_recording(
                            rec_id=rec_id,
                            title=title,
                            source="esp32",
                            device_id="xiaozhi-esp32",
                            file_path=str(file_path),
                            audio_format="ogg",
                        )
                        started_monotonic = time.monotonic()
                        with self._lock:
                            self._active_sessions[rec_id] = {
                                "rec_id": rec_id,
                                "title": title,
                                "device_id": "xiaozhi-esp32",
                                "started_at": time.time(),
                                "format": "ogg",
                            }

                    writer.write_packet(bytes(message))
                    if time.monotonic() - started_monotonic >= _MAX_DURATION_SEC:
                        dur = self._finalize_session(rec_id, writer, file_path)
                        await websocket.send(
                            json.dumps({
                                "type": "record_saved",
                                "rec_id": rec_id,
                                "duration_sec": dur,
                                "status": "max_duration_reached",
                            })
                        )
                        writer = None
                        rec_id = ""
                        file_path = None
                        break
        except Exception:
            pass
        finally:
            if writer is not None and rec_id and file_path is not None:
                self._finalize_session(rec_id, writer, file_path)

    def _finalize_session(
        self,
        rec_id: str,
        writer: OggOpusWriter | PcmWavWriter,
        file_path: Path,
    ) -> float:
        dur = writer.close()
        size_bytes = int(file_path.stat().st_size) if file_path.is_file() else 0
        with self._lock:
            self._active_sessions.pop(rec_id, None)
        self.db.finish_recording(rec_id, duration_sec=dur, size_bytes=size_bytes, status="saved")
        if self.db.get_setting("rec_stt_auto", "0") == "1" and size_bytes > 256:
            self.start_transcribe_async(rec_id)
        return dur

    # --- PC Mic Upload ---

    def save_uploaded_recording(
        self,
        *,
        audio_b64: str,
        audio_format: str = "webm",
        duration_sec: float = 0.0,
        title: str = "",
    ) -> dict[str, Any]:
        raw = base64.b64decode(audio_b64)
        if not raw or len(raw) > 50_000_000:
            raise ValueError("Ukuran audio tidak valid (maks 50 MB).")
        clean_ext = re.sub(r"[^a-z0-9]", "", str(audio_format or "webm").lower()) or "webm"
        if clean_ext not in ("webm", "ogg", "wav", "mp3", "m4a"):
            clean_ext = "webm"
        num = self.db.next_recording_number()
        final_title = str(title or "").strip() or f"Rekaman {num}"
        ts = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S")
        rec_id = new_id("rec")
        file_path = self.recordings_dir / f"rekaman_{num:03d}_{ts}_{rec_id}.{clean_ext}"
        file_path.write_bytes(raw)
        self.db.create_recording(
            rec_id=rec_id,
            title=final_title,
            source="pc_mic",
            device_id="pc-browser",
            file_path=str(file_path),
            audio_format=clean_ext,
        )
        self.db.finish_recording(
            rec_id,
            duration_sec=round(float(duration_sec or 0.0), 2),
            size_bytes=len(raw),
            status="saved",
        )
        if self.db.get_setting("rec_stt_auto", "0") == "1":
            self.start_transcribe_async(rec_id)
        return self.db.get_recording(rec_id) or {}

    # --- Cloudflare Tunnel Manager ---

    def start_tunnel(self) -> dict[str, Any]:
        with self._lock:
            self.stop_tunnel()
            cf_bin = find_cloudflared_binary(self.data_dir)
            if not cf_bin:
                self._tunnel_status = "error"
                self._tunnel_error = "cloudflared belum terpasang di PC. Pasang lewat winget install Cloudflare.cloudflared."
                return {"status": "error", "message": self._tunnel_error}

            mode = self.db.get_setting("rec_tunnel_mode", "lan")
            if mode == "named":
                cf_tok = self.db.get_setting("rec_cf_tunnel_token", "")
                if not cf_tok:
                    self._tunnel_status = "error"
                    self._tunnel_error = "Token Cloudflare Named Tunnel belum diisi."
                    return {"status": "error", "message": self._tunnel_error}
                cmd = [cf_bin, "tunnel", "--no-autoupdate", "run", "--token", cf_tok]
            elif mode == "quick":
                cmd = [cf_bin, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self._port}"]
            else:
                self._tunnel_status = "stopped"
                self._tunnel_error = ""
                return {"status": "success", "message": "Mode saat ini hanya Lokal (LAN)."}

            self._tunnel_status = "starting"
            self._tunnel_error = ""
            self._quick_tunnel_url = ""

            creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                )
            except Exception as exc:
                self._tunnel_status = "error"
                self._tunnel_error = f"Gagal menjalankan cloudflared: {exc}"
                return {"status": "error", "message": self._tunnel_error}

            self._tunnel_proc = proc
            self._tunnel_thread = threading.Thread(
                target=self._watch_tunnel_proc,
                args=(proc, mode),
                name="XiaoDesk-Cloudflared",
                daemon=True,
            )
            self._tunnel_thread.start()
            return {"status": "success", "message": "Cloudflare Tunnel sedang dijalankan..."}

    def _watch_tunnel_proc(self, proc: subprocess.Popen[str], mode: str) -> None:
        url_re = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                low = line.lower()
                if mode == "quick":
                    m = url_re.search(line)
                    if m:
                        self._quick_tunnel_url = m.group(0)
                        self._tunnel_status = "running"
                        self._tunnel_error = ""
                elif mode == "named":
                    if "registered tunnel connection" in low or "connection" in low and "registered" in low:
                        self._tunnel_status = "running"
                        self._tunnel_error = ""
                if "err" in low and ("unauthorized" in low or "invalid" in low or "failed" in low):
                    self._tunnel_error = line.strip()[-220:]
        except Exception:
            pass
        finally:
            code = proc.poll()
            with self._lock:
                if self._tunnel_proc is proc:
                    self._tunnel_proc = None
                    if self._tunnel_status != "stopped":
                        self._tunnel_status = "error" if (code and code != 0) else "stopped"
                        if code and not self._tunnel_error:
                            self._tunnel_error = f"cloudflared berhenti (exit code {code})."

    def stop_tunnel(self) -> None:
        with self._lock:
            proc = self._tunnel_proc
            self._tunnel_proc = None
            self._tunnel_status = "stopped"
            self._quick_tunnel_url = ""
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    # --- Speech-to-Text (STT) ---

    def start_transcribe_async(self, rec_id: str) -> dict[str, Any]:
        rec = self.db.get_recording(rec_id)
        if not rec:
            return {"status": "error", "message": "Rekaman tidak ditemukan."}
        self.db.update_recording_transcript(rec_id, status="processing", error="")
        t = threading.Thread(
            target=self._run_transcribe,
            args=(rec_id,),
            name=f"XiaoDesk-STT-{rec_id}",
            daemon=True,
        )
        t.start()
        return {"status": "success", "rec_id": rec_id, "transcript_status": "processing"}

    def _run_transcribe(self, rec_id: str) -> None:
        rec = self.db.get_recording(rec_id)
        if not rec:
            return
        audio_path = Path(rec["file_path"])
        if not audio_path.is_file():
            self.db.update_recording_transcript(rec_id, status="error", error="File audio tidak ditemukan di disk.")
            return

        engine = self.db.get_setting("rec_stt_engine", "groq")
        lang = self.db.get_setting("rec_stt_language", "id")
        try:
            if engine in ("groq", "openai"):
                text = self._transcribe_cloud_whisper(audio_path, engine=engine, language=lang)
            else:
                text = self._transcribe_faster_whisper(audio_path, language=lang)
            self.db.update_recording_transcript(
                rec_id,
                transcript=text.strip(),
                status="done",
                engine=engine,
                error="",
            )
        except Exception as exc:
            self.db.update_recording_transcript(
                rec_id,
                status="error",
                engine=engine,
                error=str(exc)[:300],
            )

    def _transcribe_cloud_whisper(self, audio_path: Path, *, engine: str, language: str) -> str:
        api_key = self.db.get_setting("rec_stt_api_key", "")
        if not api_key:
            raise ValueError(f"API Key untuk {engine.upper()} belum diatur di Pengaturan STT.")

        custom_url = self.db.get_setting("rec_stt_api_url", "").strip()
        custom_model = self.db.get_setting("rec_stt_model", "").strip()
        if engine == "groq":
            url = custom_url or "https://api.groq.com/openai/v1/audio/transcriptions"
            model = custom_model or "whisper-large-v3-turbo"
        else:
            url = custom_url or "https://api.openai.com/v1/audio/transcriptions"
            model = custom_model or "whisper-1"

        fields: dict[str, str] = {"model": model, "response_format": "json"}
        if language and language != "auto":
            fields["language"] = language

        body, content_type = _build_multipart_form(
            fields,
            "file",
            audio_path.name,
            audio_path.read_bytes(),
        )
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": content_type,
                "User-Agent": "XiaoDesk/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return str(data.get("text") or "")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:240]
            raise RuntimeError(f"HTTP {e.code} dari {engine}: {err_body}") from e

    def _transcribe_faster_whisper(self, audio_path: Path, *, language: str) -> str:
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Paket 'faster-whisper' belum terpasang. Jalankan: .\\.venv\\Scripts\\pip install faster-whisper"
            ) from exc

        model_name = self.db.get_setting("rec_stt_model", "").strip() or "small"
        model = WhisperModel(model_name, device="auto", compute_type="int8")
        kwargs: dict[str, Any] = {"beam_size": 5}
        if language and language != "auto":
            kwargs["language"] = language
        segments, _info = model.transcribe(str(audio_path), **kwargs)
        return " ".join(seg.text.strip() for seg in segments if seg.text.strip())
