"""XiaoDesk Real-Time Voice Recording Service (Cloudflare Workers Relay).

Features:
- Connects outbound to a permanent Cloudflare Workers WebSocket Relay (*.workers.dev)
  with zero local port forwarding, zero domain purchase, and zero cloudflared binary.
- Pure-Python RFC 7845 Ogg/Opus container writer (zero extra audio dependencies)
  plus PCM->WAV fallback.
- Persistent room_id + 256-bit auth token encrypted with Windows DPAPI (restart-proof).
- Automatic exponential-backoff reconnect when Windows restarts or network drops.
- PC microphone audio upload support & Speech-to-Text (Groq Whisper, OpenAI, faster-whisper).
"""

from __future__ import annotations

import asyncio
import base64
import gc
import importlib.util
import json
import os
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.desktop_app.security import mask_secret_preview, new_id


# Set your deployed Cloudflare Worker URL once here before distributing XiaoDesk
# (e.g. "wss://xiaodesk-relay.<your-subdomain>.workers.dev") so end users get a
# permanent recording link automatically with zero manual setup.
DEFAULT_RELAY_URL = os.environ.get(
    "XIAODESK_RELAY_URL",
    "wss://xiaodesk-relay.franklnlynirsyad.workers.dev",
).strip()

MAX_FRAME_BYTES = 16 * 1024
MAX_RECORDING_SECONDS = 4 * 3600
KEEPALIVE_INTERVAL_SEC = 25.0


# ---------------------------------------------------------------------------
# Pure-Python RFC 7845 Ogg/Opus Streaming Container Writer
# ---------------------------------------------------------------------------

def _make_ogg_crc_table() -> list[int]:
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


_OGG_CRC_TABLE = _make_ogg_crc_table()


def _ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _OGG_CRC_TABLE[((crc >> 24) ^ b) & 0xFF]
    return crc


class OggOpusWriter:
    """Streams raw Opus packets directly into a standard RFC 7845 .ogg file."""

    def __init__(
        self,
        path: Path,
        *,
        sample_rate: int = 16000,
        channels: int = 1,
        frame_duration_ms: int = 60,
        pre_skip: int = 312,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.sample_rate = max(8000, int(sample_rate or 16000))
        self.channels = 1 if int(channels or 1) <= 1 else 2
        self.frame_duration_ms = max(10, min(120, int(frame_duration_ms or 60)))
        self.samples_per_frame_48k = int(48000 * self.frame_duration_ms / 1000)
        self.pre_skip = pre_skip
        self.serial = secrets.randbits(31) or 1
        self.page_seq = 0
        self.granule_pos = 0
        self.packet_count = 0
        self._fp = self.path.open("wb")
        self._closed = False
        self._write_headers()

    def _build_page(self, packet: bytes, *, header_type: int = 0x00, granule: int = 0, empty_eos: bool = False) -> bytes:
        if empty_eos and not packet:
            seg_table = b""
            n_segments = 0
        else:
            segments: list[int] = []
            rem = len(packet)
            while rem >= 255:
                segments.append(255)
                rem -= 255
            segments.append(rem)
            seg_table = bytes(segments)
            n_segments = len(segments)
        header = struct.pack(
            "<4sBBqIIIB",
            b"OggS",
            0,
            header_type,
            granule,
            self.serial,
            self.page_seq,
            0,
            n_segments,
        )
        self.page_seq += 1
        page_wo_crc = header + seg_table + packet
        crc = _ogg_crc(page_wo_crc)
        return page_wo_crc[:22] + struct.pack("<I", crc) + page_wo_crc[26:]

    def _write_headers(self) -> None:
        opus_head = struct.pack(
            "<8sBBHIhB",
            b"OpusHead",
            1,
            self.channels,
            self.pre_skip,
            self.sample_rate,
            0,
            0,
        )
        self._fp.write(self._build_page(opus_head, header_type=0x02, granule=0))

        vendor = b"XiaoDesk"
        opus_tags = (
            b"OpusTags"
            + struct.pack("<I", len(vendor))
            + vendor
            + struct.pack("<I", 0)
        )
        self._fp.write(self._build_page(opus_tags, header_type=0x00, granule=0))
        self._fp.flush()

    def write_packet(self, opus_packet: bytes) -> None:
        if self._closed or not opus_packet:
            return
        self.granule_pos += self.samples_per_frame_48k
        self.packet_count += 1
        self._fp.write(self._build_page(opus_packet, header_type=0x00, granule=self.granule_pos))

    @property
    def duration_sec(self) -> float:
        return round(self.packet_count * (self.frame_duration_ms / 1000.0), 2)

    def close(self) -> int:
        if self._closed:
            return self.path.stat().st_size if self.path.is_file() else 0
        self._closed = True
        try:
            eos_page = self._build_page(b"", header_type=0x04, granule=self.granule_pos, empty_eos=True)
            self._fp.write(eos_page)
            self._fp.flush()
        finally:
            self._fp.close()
        return self.path.stat().st_size if self.path.is_file() else 0


class PcmWavWriter:
    """Fallback writer if a device sends raw 16-bit PCM frames instead of Opus."""

    def __init__(self, path: Path, *, sample_rate: int = 16000, channels: int = 1) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.sample_rate = max(8000, int(sample_rate or 16000))
        self.channels = 1 if int(channels or 1) <= 1 else 2
        self._wav = wave.open(str(self.path), "wb")
        self._wav.setnchannels(self.channels)
        self._wav.setsampwidth(2)
        self._wav.setframerate(self.sample_rate)
        self.bytes_written = 0
        self._closed = False

    def write_packet(self, pcm_bytes: bytes) -> None:
        if self._closed or not pcm_bytes:
            return
        self._wav.writeframes(pcm_bytes)
        self.bytes_written += len(pcm_bytes)

    @property
    def duration_sec(self) -> float:
        denom = self.sample_rate * self.channels * 2
        return round(self.bytes_written / denom, 2) if denom else 0.0

    def close(self) -> int:
        if self._closed:
            return self.path.stat().st_size if self.path.is_file() else 0
        self._closed = True
        self._wav.close()
        return self.path.stat().st_size if self.path.is_file() else 0


def normalize_relay_base(raw: str) -> str:
    """Normalize a Cloudflare Workers URL into a clean wss://host (or ws://host for local dev)."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "wss://" + s
    parsed = urlparse(s)
    scheme = (parsed.scheme or "wss").lower()
    if scheme == "https":
        scheme = "wss"
    elif scheme == "http":
        scheme = "ws"
    elif scheme not in ("wss", "ws"):
        raise ValueError("URL Relay harus menggunakan https:// atau wss://.")
    host = (parsed.netloc or "").strip().rstrip("/")
    if not host:
        raise ValueError("Host URL Relay tidak valid.")
    return f"{scheme}://{host}"


# ---------------------------------------------------------------------------
# Recording Service (Cloudflare Workers Relay Client + STT)
# ---------------------------------------------------------------------------

class RecordingService:
    """Manages outbound Cloudflare Workers Relay connection, audio saving, and STT."""

    def __init__(self, db: Any, recordings_dir: Path, data_dir: Path | None = None) -> None:
        self.db = db
        self.recordings_dir = Path(recordings_dir)
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir = Path(data_dir) if data_dir else self.recordings_dir.parent

        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop_event: asyncio.Event | None = None
        self._reconnect_event: asyncio.Event | None = None

        self._relay_status: str = "disconnected"  # unconfigured | connecting | connected | error
        self._relay_error: str = ""
        self._active_sessions: dict[str, dict[str, Any]] = {}
        self.stt_models_dir = (self.data_dir or self.recordings_dir.parent / "Data") / "stt_models"
        self.stt_models_dir.mkdir(parents=True, exist_ok=True)
        self._fw_lock = threading.Lock()
        self._fw_model: Any = None
        self._fw_model_name: str = ""
        self._local_stt_install: dict[str, Any] = {
            "state": "idle",  # idle | installing_pkg | downloading_model | ready | error
            "message": "",
            "error": "",
            "model_name": "small",
            "progress_pct": 0,
            "downloaded_mb": 0.0,
            "total_mb": 0.0,
        }

        self._ensure_defaults()

    # -- Persistent Configuration (SQLite + DPAPI) --------------------------

    def _ensure_defaults(self) -> None:
        if not self.db.get_setting("rec_room_id", ""):
            self.db.set_setting("rec_room_id", secrets.token_urlsafe(12))
        if not self.db.get_setting("rec_auth_token", ""):
            self.db.set_setting("rec_auth_token", secrets.token_urlsafe(24), is_secret=True)
        if not self.db.get_setting("rec_relay_url", "") and DEFAULT_RELAY_URL:
            try:
                self.db.set_setting("rec_relay_url", normalize_relay_base(DEFAULT_RELAY_URL))
            except Exception:
                pass
        if not self.db.get_setting("rec_stt_engine", ""):
            self.db.set_setting("rec_stt_engine", "groq")
        if not self.db.get_setting("rec_stt_language", ""):
            self.db.set_setting("rec_stt_language", "id")
        if self.db.get_setting("rec_stt_auto", "") == "":
            self.db.set_setting("rec_stt_auto", "0")

    def get_room_id(self) -> str:
        rid = str(self.db.get_setting("rec_room_id", "") or "").strip()
        if not rid:
            rid = secrets.token_urlsafe(12)
            self.db.set_setting("rec_room_id", rid)
        return rid

    def get_auth_token(self) -> str:
        tok = str(self.db.get_setting("rec_auth_token", "") or "").strip()
        if not tok:
            tok = secrets.token_urlsafe(24)
            self.db.set_setting("rec_auth_token", tok, is_secret=True)
        return tok

    def get_relay_url(self) -> str:
        saved = str(self.db.get_setting("rec_relay_url", "") or "").strip()
        if saved:
            try:
                return normalize_relay_base(saved)
            except Exception:
                return saved
        if DEFAULT_RELAY_URL:
            try:
                return normalize_relay_base(DEFAULT_RELAY_URL)
            except Exception:
                return DEFAULT_RELAY_URL
        return ""

    def generate_new_link(self) -> dict[str, Any]:
        """Generate a fresh room_id + 256-bit token and immediately reconnect relay."""
        new_room = secrets.token_urlsafe(12)
        new_tok = secrets.token_urlsafe(24)
        self.db.set_setting("rec_room_id", new_room)
        self.db.set_setting("rec_auth_token", new_tok, is_secret=True)
        self.trigger_reconnect()
        return self.get_config(include_token=True)

    def get_config(self, *, include_token: bool = False) -> dict[str, Any]:
        relay_base = self.get_relay_url()
        room_id = self.get_room_id()
        tok = self.get_auth_token()
        masked = mask_secret_preview(tok)

        esp32_url_full = f"{relay_base}/ws/record/{room_id}?token={tok}" if relay_base else ""
        esp32_url_masked = f"{relay_base}/ws/record/{room_id}?token={masked}" if relay_base else ""

        stt_key = str(self.db.get_setting("rec_stt_api_key", "") or "")

        with self._lock:
            now_mono = time.monotonic()
            active_list = []
            for s in self._active_sessions.values():
                last_ago = now_mono - float(s.get("last_packet_mono", s["mono_start"]))
                is_voice = bool(s.get("last_pkt_bytes", 0) > 18 and last_ago < 1.2)
                wave_bars = list(s.get("waveform") or [])
                if last_ago > 1.2:
                    # Decay waveform smoothly when silent / waiting for packets
                    wave_bars = [round(max(0.06, v * 0.35), 2) for v in wave_bars]
                active_list.append(
                    {
                        "rec_id": s["rec_id"],
                        "title": s["title"],
                        "source": s["source"],
                        "duration_sec": s["writer"].duration_sec,
                        "elapsed_sec": round(max(0.0, now_mono - s["mono_start"]), 1),
                        "started_at": s["started_at"],
                        "packets_received": int(s.get("packets_received", 0)),
                        "bytes_received": int(s.get("bytes_received", 0)),
                        "audio_level": round(float(s.get("audio_level", 0.0)) if last_ago < 1.2 else 0.05, 2),
                        "voice_detected": is_voice,
                        "waveform": wave_bars[-24:],
                    }
                )
            relay_status = self._relay_status if relay_base else "unconfigured"
            relay_error = self._relay_error

        return {
            "relay_url": relay_base,
            "relay_configured": bool(relay_base),
            "relay_status": relay_status,
            "relay_error": relay_error,
            "room_id": room_id,
            "esp32_url": esp32_url_full if include_token else esp32_url_masked,
            "esp32_url_full": esp32_url_full,
            "token_preview": masked,
            "stt_engine": str(self.db.get_setting("rec_stt_engine", "groq") or "groq"),
            "stt_language": str(self.db.get_setting("rec_stt_language", "id") or "id"),
            "stt_model": str(self.db.get_setting("rec_stt_model", "") or ""),
            "stt_api_url": str(self.db.get_setting("rec_stt_api_url", "") or ""),
            "stt_auto": str(self.db.get_setting("rec_stt_auto", "0")) == "1",
            "has_stt_key": bool(stt_key),
            "stt_key_preview": mask_secret_preview(stt_key),
            "recordings_dir": str(self.recordings_dir),
            "active_sessions": active_list,
            "is_recording": bool(active_list),
            "local_stt": self.get_local_stt_status(),
        }

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        need_reconnect = False

        if "relay_url" in payload:
            raw_url = str(payload.get("relay_url") or "").strip()
            norm = normalize_relay_base(raw_url) if raw_url else ""
            if norm != self.get_relay_url():
                self.db.set_setting("rec_relay_url", norm)
                need_reconnect = True

        if "stt_engine" in payload:
            eng = str(payload["stt_engine"] or "groq").strip().lower()
            if eng in ("groq", "openai", "faster_whisper"):
                self.db.set_setting("rec_stt_engine", eng)

        if "stt_language" in payload:
            lang = str(payload["stt_language"] or "id").strip()[:12]
            self.db.set_setting("rec_stt_language", lang or "id")

        if "stt_model" in payload:
            self.db.set_setting("rec_stt_model", str(payload["stt_model"] or "").strip()[:120])

        if "stt_api_url" in payload:
            self.db.set_setting("rec_stt_api_url", str(payload["stt_api_url"] or "").strip()[:260])

        if "stt_auto" in payload:
            self.db.set_setting("rec_stt_auto", "1" if payload["stt_auto"] else "0")

        if "stt_api_key" in payload and str(payload["stt_api_key"]).strip():
            self.db.set_setting("rec_stt_api_key", str(payload["stt_api_key"]).strip(), is_secret=True)

        if need_reconnect:
            self.trigger_reconnect()

        return self.get_config(include_token=False)

    # -- Lifecycle & Outbound Cloudflare Workers Relay Loop -----------------

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run_loop, name="XiaoDesk-Relay", daemon=True)
            self._thread.start()

    def trigger_reconnect(self) -> None:
        with self._lock:
            loop = self._loop
            ev = self._reconnect_event
        if loop and ev:
            try:
                loop.call_soon_threadsafe(ev.set)
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            loop = self._loop
            ev = self._stop_event
        if loop and ev:
            try:
                loop.call_soon_threadsafe(ev.set)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop
            self._stop_event = asyncio.Event()
            self._reconnect_event = asyncio.Event()
        try:
            loop.run_until_complete(self._relay_loop())
        finally:
            try:
                loop.close()
            except Exception:
                pass

    async def _relay_loop(self) -> None:
        try:
            import websockets
        except Exception as exc:
            with self._lock:
                self._relay_status = "error"
                self._relay_error = f"Paket 'websockets' tidak tersedia: {exc}"
            return

        backoff = 1.0
        assert self._stop_event is not None
        assert self._reconnect_event is not None

        while not self._stop_event.is_set():
            self._reconnect_event.clear()
            relay_base = self.get_relay_url()
            if not relay_base:
                with self._lock:
                    self._relay_status = "unconfigured"
                    self._relay_error = ""
                await self._wait_stop_or_reconnect(timeout=5.0)
                continue

            room_id = self.get_room_id()
            token = self.get_auth_token()
            host_url = f"{relay_base}/ws/host/{room_id}?token={token}"

            with self._lock:
                self._relay_status = "connecting"
                self._relay_error = ""

            try:
                async with websockets.connect(
                    host_url,
                    max_size=MAX_FRAME_BYTES * 2,
                    ping_interval=None,
                    open_timeout=15,
                    close_timeout=5,
                ) as ws:
                    backoff = 1.0
                    with self._lock:
                        self._relay_status = "connected"
                        self._relay_error = ""

                    await self._handle_relay_connection(ws)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                with self._lock:
                    self._relay_status = "error"
                    self._relay_error = str(exc)[:180]
                if self._reconnect_event.is_set():
                    backoff = 1.0
                    continue
                await self._wait_stop_or_reconnect(timeout=backoff)
                backoff = min(backoff * 2.0, 15.0)

        with self._lock:
            self._relay_status = "disconnected"

    async def _wait_stop_or_reconnect(self, *, timeout: float) -> None:
        assert self._stop_event is not None
        assert self._reconnect_event is not None
        stop_task = asyncio.create_task(self._stop_event.wait())
        recon_task = asyncio.create_task(self._reconnect_event.wait())
        try:
            await asyncio.wait({stop_task, recon_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop_task.cancel()
            recon_task.cancel()

    async def _handle_relay_connection(self, ws: Any) -> None:
        assert self._stop_event is not None
        assert self._reconnect_event is not None

        session: dict[str, Any] | None = None
        session_key = f"relay_{id(ws)}"

        async def _keepalive() -> None:
            while not self._stop_event.is_set() and not self._reconnect_event.is_set():
                await asyncio.sleep(KEEPALIVE_INTERVAL_SEC)
                try:
                    await ws.send("ping")
                except Exception:
                    return

        async def _watch_control() -> None:
            await self._wait_stop_or_reconnect(timeout=3600 * 24)
            try:
                await ws.close(1000, "Reconnecting")
            except Exception:
                pass

        ka_task = asyncio.create_task(_keepalive())
        ctrl_task = asyncio.create_task(_watch_control())

        def _begin_session(meta: dict[str, Any]) -> dict[str, Any]:
            rec_id = new_id("rec")
            num = self.db.next_recording_number()
            title = str(meta.get("title") or f"Rekaman {num}").strip()
            fmt = str(meta.get("format") or "opus").lower()
            sample_rate = int(meta.get("sample_rate") or 16000)
            channels = int(meta.get("channels") or 1)
            frame_ms = int(meta.get("frame_duration") or 60)
            device_id = str(meta.get("device_id") or "esp32")[:64]

            ts_tag = time.strftime("%Y%m%d_%H%M%S")
            ext = "wav" if fmt == "pcm" else "ogg"
            file_path = self.recordings_dir / f"{ts_tag}_{rec_id}.{ext}"

            writer: OggOpusWriter | PcmWavWriter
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
                file_path=str(file_path),
                source="esp32",
                audio_format=ext,
                device_id=device_id,
            )
            now_m = time.monotonic()
            sess = {
                "rec_id": rec_id,
                "title": title,
                "source": "esp32",
                "writer": writer,
                "file_path": file_path,
                "started_at": time.time(),
                "mono_start": now_m,
                "last_packet_mono": now_m,
                "packets_received": 0,
                "bytes_received": 0,
                "last_pkt_bytes": 0,
                "audio_level": 0.08,
                "waveform": [0.08] * 24,
            }
            with self._lock:
                self._active_sessions[session_key] = sess
            return sess

        def _finish_session() -> dict[str, Any] | None:
            nonlocal session
            if not session:
                return None
            sess = session
            session = None
            with self._lock:
                self._active_sessions.pop(session_key, None)

            size_bytes = sess["writer"].close()
            dur = sess["writer"].duration_sec
            if dur <= 0.05:
                dur = round(max(0.0, time.monotonic() - sess["mono_start"]), 2)
            self.db.finish_recording(
                sess["rec_id"],
                duration_sec=dur,
                size_bytes=size_bytes,
                status="saved",
            )
            rec = self.db.get_recording(sess["rec_id"])
            if str(self.db.get_setting("rec_stt_auto", "0")) == "1" and size_bytes > 100:
                self.start_transcribe_async(sess["rec_id"])
            return rec

        async def _stall_watchdog() -> None:
            # Auto-stop & save if ESP32 drops power/Wi-Fi abruptly (>12s without packets).
            while not self._stop_event.is_set() and not self._reconnect_event.is_set():
                await asyncio.sleep(2.0)
                if session:
                    idle_sec = time.monotonic() - float(session.get("last_packet_mono", session["mono_start"]))
                    if idle_sec >= 12.0:
                        _finish_session()

        wd_task = asyncio.create_task(_stall_watchdog())

        try:
            async for message in ws:
                if isinstance(message, str):
                    if message == "pong":
                        continue
                    try:
                        data = json.loads(message)
                    except Exception:
                        continue
                    mtype = str(data.get("type") or "").lower()
                    if mtype == "relay_ready":
                        with self._lock:
                            self._relay_status = "connected"
                            self._relay_error = ""
                    elif mtype == "relay_device_connected":
                        continue
                    elif mtype == "record_start":
                        if session:
                            _finish_session()
                        session = _begin_session(data)
                        await ws.send(json.dumps({
                            "type": "record_ack",
                            "rec_id": session["rec_id"],
                            "title": session["title"],
                        }))
                    elif mtype in ("record_stop", "relay_device_disconnected"):
                        saved = _finish_session()
                        if mtype == "record_stop" and saved:
                            try:
                                await ws.send(json.dumps({
                                    "type": "record_saved",
                                    "rec_id": saved.get("rec_id", ""),
                                    "title": saved.get("title", ""),
                                    "duration_sec": saved.get("duration_sec", 0),
                                }))
                            except Exception:
                                pass
                    elif mtype == "ping":
                        await ws.send(json.dumps({"type": "pong"}))
                elif isinstance(message, (bytes, bytearray)):
                    if len(message) > MAX_FRAME_BYTES:
                        continue
                    if not session:
                        session = _begin_session({"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60})
                    now_m = time.monotonic()
                    if now_m - session["mono_start"] > MAX_RECORDING_SECONDS:
                        _finish_session()
                        continue
                    pkt = bytes(message)
                    session["writer"].write_packet(pkt)
                    pkt_len = len(pkt)
                    # Opus VBR packet size reflects voice energy (DTX silence ~1-3B, speech ~25-140B)
                    lvl = min(1.0, max(0.08, (pkt_len - 4) / 110.0))
                    with self._lock:
                        session["last_packet_mono"] = now_m
                        session["packets_received"] = int(session.get("packets_received", 0)) + 1
                        session["bytes_received"] = int(session.get("bytes_received", 0)) + pkt_len
                        session["last_pkt_bytes"] = pkt_len
                        session["audio_level"] = lvl
                        wf = list(session.get("waveform") or [])
                        wf.append(round(lvl, 2))
                        session["waveform"] = wf[-24:]
        finally:
            ka_task.cancel()
            ctrl_task.cancel()
            wd_task.cancel()
            if session:
                _finish_session()

    # -- PC Browser Microphone Upload ---------------------------------------

    def save_uploaded_recording(
        self,
        *,
        audio_b64: str,
        audio_format: str = "webm",
        duration_sec: float = 0.0,
        title: str = "",
    ) -> dict[str, Any]:
        raw = base64.b64decode(audio_b64)
        if not raw:
            raise ValueError("Data audio kosong.")
        if len(raw) > 30 * 1024 * 1024:
            raise ValueError("Ukuran file rekaman melebihi batas 30 MB.")

        ext = "".join(ch for ch in (audio_format or "webm").lower() if ch.isalnum())[:8] or "webm"
        if ext not in ("webm", "ogg", "wav", "mp3", "m4a"):
            ext = "webm"

        rec_id = new_id("rec")
        num = self.db.next_recording_number()
        final_title = (title or f"Rekaman {num}").strip()
        ts_tag = time.strftime("%Y%m%d_%H%M%S")
        file_path = self.recordings_dir / f"{ts_tag}_{rec_id}.{ext}"
        file_path.write_bytes(raw)

        self.db.create_recording(
            rec_id=rec_id,
            title=final_title,
            file_path=str(file_path),
            source="pc_mic",
            audio_format=ext,
            device_id="pc_mic",
        )
        self.db.finish_recording(
            rec_id,
            duration_sec=round(max(0.0, float(duration_sec or 0.0)), 2),
            size_bytes=len(raw),
            status="saved",
        )
        rec = self.db.get_recording(rec_id)
        if str(self.db.get_setting("rec_stt_auto", "0")) == "1":
            self.start_transcribe_async(rec_id)
        return rec or {}

    # -- Speech-to-Text (STT) -----------------------------------------------

    def start_transcribe_async(self, rec_id: str) -> dict[str, Any]:
        rec = self.db.get_recording(rec_id)
        if not rec:
            return {"status": "error", "message": "Rekaman tidak ditemukan."}
        self.db.update_recording_transcript(rec_id, status="processing", error="")
        threading.Thread(target=self._run_transcribe, args=(rec_id,), daemon=True).start()
        return {"status": "success", "rec_id": rec_id, "transcript_status": "processing"}

    def _run_transcribe(self, rec_id: str) -> None:
        rec = self.db.get_recording(rec_id)
        if not rec:
            return
        file_path = Path(rec.get("file_path") or "")
        if not file_path.is_file():
            self.db.update_recording_transcript(rec_id, status="error", error="File audio tidak ditemukan.")
            return

        engine = str(self.db.get_setting("rec_stt_engine", "groq") or "groq").lower()
        language = str(self.db.get_setting("rec_stt_language", "id") or "id")
        model = str(self.db.get_setting("rec_stt_model", "") or "").strip()
        api_key = str(self.db.get_setting("rec_stt_api_key", "") or "").strip()
        custom_url = str(self.db.get_setting("rec_stt_api_url", "") or "").strip()

        try:
            if engine == "faster_whisper":
                text = self._transcribe_faster_whisper(file_path, language=language, model_name=model or "small")
            else:
                if not api_key:
                    raise RuntimeError("API key STT belum diisi di Pengaturan Perekaman.")
                if engine == "groq":
                    endpoint = custom_url or "https://api.groq.com/openai/v1/audio/transcriptions"
                    mdl = model or "whisper-large-v3-turbo"
                else:
                    endpoint = custom_url or "https://api.openai.com/v1/audio/transcriptions"
                    mdl = model or "whisper-1"
                text = self._transcribe_openai_compatible(
                    file_path,
                    endpoint=endpoint,
                    api_key=api_key,
                    model=mdl,
                    language=language,
                )
            self.db.update_recording_transcript(rec_id, transcript=text.strip(), status="done", engine=engine, error="")
        except Exception as exc:
            self.db.update_recording_transcript(rec_id, status="error", engine=engine, error=str(exc)[:180])

    # -- Local STT (faster-whisper int8 CPU, 1-click in-app setup) ----------

    _LOCAL_STT_CATALOG: tuple[dict[str, Any], ...] = (
        {"name": "small", "repo": "Systran/faster-whisper-small", "label": "Direkomendasikan", "est_mb": 486},
        {"name": "base", "repo": "Systran/faster-whisper-base", "label": "Lebih Ringan", "est_mb": 145},
        {"name": "tiny", "repo": "Systran/faster-whisper-tiny", "label": "Super Ringan", "est_mb": 75},
        {"name": "medium", "repo": "Systran/faster-whisper-medium", "label": "Ekstra Akurat", "est_mb": 1530},
    )

    def _find_local_model_dir(self, model_name: str) -> Path | None:
        mdl = (model_name or "small").strip().lower()
        if not mdl or not self.stt_models_dir.is_dir():
            return None
        exact = self.stt_models_dir / f"models--Systran--faster-whisper-{mdl}"
        if exact.is_dir():
            return exact
        token = f"faster-whisper-{mdl}"
        for entry in self.stt_models_dir.iterdir():
            if entry.is_dir() and entry.name.lower().endswith(token):
                return entry
        return None

    def _dir_size_bytes(self, root: Path, *, follow_symlinks: bool = True) -> int:
        total = 0
        if not root.is_dir():
            return 0
        seen: set[tuple[int, int]] = set()
        for p in root.rglob("*"):
            try:
                if not follow_symlinks and p.is_symlink():
                    continue
                if p.is_file():
                    st = p.stat()
                    key = (st.st_dev, st.st_ino)
                    if st.st_ino and key in seen:
                        continue
                    if st.st_ino:
                        seen.add(key)
                    total += st.st_size
            except Exception:
                pass
        return total

    def _is_local_model_cached(self, model_name: str) -> bool:
        entry = self._find_local_model_dir(model_name)
        if not entry:
            return False
        return any(entry.rglob("model.bin"))

    def _list_local_models(self, active_model: str) -> tuple[list[dict[str, Any]], float]:
        items: list[dict[str, Any]] = []
        total_disk_bytes = 0
        for meta in self._LOCAL_STT_CATALOG:
            name = meta["name"]
            entry = self._find_local_model_dir(name)
            downloaded = bool(entry and any(entry.rglob("model.bin")))
            size_bytes = 0
            disk_bytes = 0
            if downloaded and entry:
                disk_bytes = self._dir_size_bytes(entry)
                snaps = entry / "snapshots"
                size_bytes = self._dir_size_bytes(snaps) if snaps.is_dir() else disk_bytes
                if size_bytes <= 0:
                    size_bytes = disk_bytes
                total_disk_bytes += disk_bytes
            items.append(
                {
                    "name": name,
                    "label": meta["label"],
                    "est_mb": meta["est_mb"],
                    "downloaded": downloaded,
                    "size_mb": round(size_bytes / (1024 * 1024), 1),
                    "disk_mb": round(disk_bytes / (1024 * 1024), 1),
                    "active": name == active_model and downloaded,
                }
            )
        return items, round(total_disk_bytes / (1024 * 1024), 1)

    def get_local_stt_status(self) -> dict[str, Any]:
        pkg_ok = importlib.util.find_spec("faster_whisper") is not None
        active_model = str(self.db.get_setting("rec_stt_model", "") or "").strip()
        if active_model not in ("tiny", "base", "small", "medium", "large-v3-turbo"):
            active_model = "small"
        models_list, total_disk_mb = self._list_local_models(active_model)
        active_entry = next((m for m in models_list if m["name"] == active_model), None)
        model_ready = pkg_ok and bool(
            self._fw_model_name == active_model or (active_entry and active_entry["downloaded"])
        )
        with self._lock:
            inst = dict(self._local_stt_install)
        state = inst.get("state") or "idle"
        if state == "idle":
            if pkg_ok and model_ready:
                state = "ready"
            elif pkg_ok:
                state = "pkg_only"
        return {
            "pkg_installed": pkg_ok,
            "model_ready": model_ready,
            "active_model": active_model,
            "active_size_mb": active_entry["size_mb"] if (active_entry and active_entry["downloaded"]) else 0.0,
            "state": state,
            "message": inst.get("message") or "",
            "error": inst.get("error") or "",
            "progress_pct": int(inst.get("progress_pct") or 0),
            "downloaded_mb": float(inst.get("downloaded_mb") or 0.0),
            "total_mb": float(inst.get("total_mb") or 0.0),
            "models": models_list,
            "total_disk_mb": total_disk_mb,
            "models_dir": str(self.stt_models_dir),
        }

    def start_install_local_stt(self, model_name: str = "small") -> dict[str, Any]:
        mdl = (model_name or "small").strip().lower()
        if mdl not in ("tiny", "base", "small", "medium"):
            mdl = "small"
        meta = next((m for m in self._LOCAL_STT_CATALOG if m["name"] == mdl), self._LOCAL_STT_CATALOG[0])
        already_cached = self._is_local_model_cached(mdl)
        pkg_ok = importlib.util.find_spec("faster_whisper") is not None
        with self._lock:
            cur = self._local_stt_install.get("state")
            if cur in ("installing_pkg", "downloading_model"):
                return {
                    "status": "success",
                    "message": "Instalasi STT lokal sedang berjalan...",
                    "local_stt": self.get_local_stt_status(),
                }
            self._local_stt_install = {
                "state": "downloading_model" if pkg_ok else "installing_pkg",
                "message": (
                    f"Mengaktifkan model '{mdl}' dari disk..."
                    if (pkg_ok and already_cached)
                    else (
                        f"Menyiapkan unduhan model '{mdl}' (~{meta['est_mb']} MB)..."
                        if pkg_ok
                        else "Memasang paket faster-whisper di latar belakang..."
                    )
                ),
                "error": "",
                "model_name": mdl,
                "progress_pct": 1,
                "downloaded_mb": 0.0,
                "total_mb": float(meta["est_mb"]),
            }

        threading.Thread(
            target=self._run_install_local_stt,
            args=(mdl,),
            name="XiaoDesk-InstallLocalSTT",
            daemon=True,
        ).start()
        return {
            "status": "success",
            "message": (
                f"Mengaktifkan model '{mdl}'..."
                if (pkg_ok and already_cached)
                else f"Memulai unduhan STT lokal ({mdl}, int8)..."
            ),
            "local_stt": self.get_local_stt_status(),
        }

    def _run_install_local_stt(self, model_name: str) -> None:
        meta = next((m for m in self._LOCAL_STT_CATALOG if m["name"] == model_name), self._LOCAL_STT_CATALOG[0])
        repo_id = meta["repo"]
        est_bytes = int(meta["est_mb"] * 1024 * 1024)
        try:
            if importlib.util.find_spec("faster_whisper") is None:
                with self._lock:
                    self._local_stt_install.update(
                        {
                            "state": "installing_pkg",
                            "message": "Memasang paket faster-whisper (1/2)...",
                            "progress_pct": 5,
                            "error": "",
                        }
                    )
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                cmd = [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--no-warn-script-location",
                    "faster-whisper",
                ]
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=600,
                    creationflags=creationflags,
                )
                if proc.returncode != 0:
                    err_tail = (proc.stderr or proc.stdout or "pip install gagal").strip().splitlines()[-1][:200]
                    raise RuntimeError(f"Gagal memasang faster-whisper: {err_tail}")
                importlib.invalidate_caches()

            already_cached = self._is_local_model_cached(model_name)
            if not already_cached:
                allow_patterns = [
                    "config.json",
                    "preprocessor_config.json",
                    "model.bin",
                    "tokenizer.json",
                    "vocabulary.*",
                ]
                total_bytes = est_bytes
                try:
                    from huggingface_hub import HfApi  # type: ignore

                    info = HfApi().model_info(repo_id=repo_id, files_metadata=True)
                    exact_sum = 0
                    for sib in (info.siblings or []):
                        fn = str(getattr(sib, "rfilename", "") or "")
                        sz = int(getattr(sib, "size", 0) or 0)
                        if sz > 0 and (
                            fn in ("config.json", "preprocessor_config.json", "model.bin", "tokenizer.json")
                            or fn.startswith("vocabulary.")
                        ):
                            exact_sum += sz
                    if exact_sum > 0:
                        total_bytes = exact_sum
                except Exception:
                    pass

                total_mb = round(total_bytes / (1024 * 1024), 1)
                with self._lock:
                    self._local_stt_install.update(
                        {
                            "state": "downloading_model",
                            "message": f"Mengunduh model '{model_name}'... 1% (0.0 / {total_mb} MB)",
                            "progress_pct": 1,
                            "downloaded_mb": 0.0,
                            "total_mb": total_mb,
                            "error": "",
                        }
                    )

                dl_state = {"bytes": 0, "done": False}
                dl_lock = threading.Lock()
                svc = self
                base_dir = self.stt_models_dir / f"models--{repo_id.replace('/', '--')}"
                blobs_root = self.stt_models_dir / "blobs"
                base_blobs_bytes = self._dir_size_bytes(blobs_root) if blobs_root.is_dir() else 0

                def _push_progress(cur_bytes: int) -> None:
                    clamped = max(0, min(cur_bytes, total_bytes))
                    pct = max(1, min(98, int((clamped / max(1, total_bytes)) * 98)))
                    dl_mb = round(clamped / (1024 * 1024), 1)
                    with svc._lock:
                        prev_pct = int(svc._local_stt_install.get("progress_pct") or 0)
                        if pct >= prev_pct:
                            svc._local_stt_install.update(
                                {
                                    "state": "downloading_model",
                                    "progress_pct": pct,
                                    "downloaded_mb": dl_mb,
                                    "total_mb": total_mb,
                                    "message": f"Mengunduh model '{model_name}'... {pct}% ({dl_mb} / {total_mb} MB)",
                                }
                            )

                def _watch_disk() -> None:
                    while not dl_state["done"]:
                        time.sleep(0.5)
                        if dl_state["done"]:
                            break
                        dir_b = svc._dir_size_bytes(base_dir)
                        delta_blobs = max(0, (svc._dir_size_bytes(blobs_root) if blobs_root.is_dir() else 0) - base_blobs_bytes)
                        est_cur = max(dl_state["bytes"], dir_b, delta_blobs)
                        if est_cur > 0:
                            _push_progress(est_cur)

                watcher = threading.Thread(target=_watch_disk, name="XiaoDesk-SttProgress", daemon=True)
                watcher.start()

                try:
                    from huggingface_hub import snapshot_download  # type: ignore
                    from tqdm.auto import tqdm as _BaseTqdm  # type: ignore

                    class _TrackedTqdm(_BaseTqdm):
                        def __init__(self, *args: Any, **kwargs: Any) -> None:
                            kwargs["disable"] = False
                            kwargs["leave"] = False
                            super().__init__(*args, **kwargs)

                        def update(self, n: float = 1) -> Any:
                            res = super().update(n)
                            try:
                                # Only count byte-level progress bars (skip file-count bars with small total)
                                if (self.total is None or self.total >= 1024) and n and n > 0:
                                    with dl_lock:
                                        dl_state["bytes"] += int(n)
                                        cur_b = dl_state["bytes"]
                                    _push_progress(cur_b)
                            except Exception:
                                pass
                            return res

                    snapshot_download(
                        repo_id=repo_id,
                        cache_dir=str(self.stt_models_dir),
                        allow_patterns=allow_patterns,
                        tqdm_class=_TrackedTqdm,
                    )
                finally:
                    dl_state["done"] = True
            else:
                with self._lock:
                    self._local_stt_install.update(
                        {
                            "state": "downloading_model",
                            "message": f"Memuat model '{model_name}' dari disk... 65%",
                            "progress_pct": 65,
                            "error": "",
                        }
                    )

            with self._lock:
                self._local_stt_install.update(
                    {
                        "state": "downloading_model",
                        "message": f"Menyiapkan model '{model_name}' di CPU (int8)... 99%",
                        "progress_pct": 99,
                    }
                )

            from faster_whisper import WhisperModel  # type: ignore

            with self._fw_lock:
                self._fw_model = WhisperModel(
                    model_name,
                    device="cpu",
                    compute_type="int8",
                    download_root=str(self.stt_models_dir),
                )
                self._fw_model_name = model_name

            self.db.set_setting("rec_stt_engine", "faster_whisper")
            self.db.set_setting("rec_stt_model", model_name)
            with self._lock:
                self._local_stt_install.update(
                    {
                        "state": "ready",
                        "message": f"Siap dipakai • faster-whisper ({model_name}, int8 offline)",
                        "error": "",
                        "model_name": model_name,
                        "progress_pct": 100,
                    }
                )
        except Exception as exc:
            with self._lock:
                self._local_stt_install.update(
                    {
                        "state": "error",
                        "message": "Instalasi STT lokal gagal.",
                        "error": str(exc)[:220],
                        "progress_pct": 0,
                    }
                )

    def delete_local_stt_model(self, model_name: str) -> dict[str, Any]:
        mdl = (model_name or "").strip().lower()
        if mdl not in ("tiny", "base", "small", "medium"):
            return {"status": "error", "message": f"Nama model tidak valid: '{mdl}'."}
        with self._lock:
            cur_state = self._local_stt_install.get("state")
            if cur_state in ("installing_pkg", "downloading_model"):
                return {
                    "status": "error",
                    "message": "Tunggu proses unduhan selesai sebelum menghapus model.",
                }
        target_dir = self._find_local_model_dir(mdl)
        if not target_dir or not target_dir.exists():
            return {"status": "error", "message": f"Model '{mdl}' tidak ditemukan di komputer ini."}

        freed_mb = round(self._dir_size_bytes(target_dir) / (1024 * 1024), 1)
        blobs_root = (self.stt_models_dir / "blobs").resolve()
        candidate_blobs: set[Path] = set()
        for p in target_dir.rglob("*"):
            try:
                if p.is_symlink():
                    tgt = p.resolve()
                    if tgt.is_file() and blobs_root in tgt.parents:
                        candidate_blobs.add(tgt)
            except Exception:
                pass

        with self._fw_lock:
            if self._fw_model_name == mdl:
                self._fw_model = None
                self._fw_model_name = ""
                gc.collect()

        last_err: Exception | None = None
        for _ in range(5):
            try:
                shutil.rmtree(target_dir)
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                gc.collect()
                time.sleep(0.2)
        if last_err is not None:
            return {"status": "error", "message": f"Gagal menghapus folder model '{mdl}': {last_err}"}

        if candidate_blobs:
            still_used: set[Path] = set()
            for entry in self.stt_models_dir.iterdir():
                if entry.is_dir() and entry.name.startswith("models--"):
                    for p in entry.rglob("*"):
                        try:
                            if p.is_symlink():
                                still_used.add(p.resolve())
                        except Exception:
                            pass
            for blob in candidate_blobs - still_used:
                try:
                    blob.unlink(missing_ok=True)
                except Exception:
                    pass

        active_model = str(self.db.get_setting("rec_stt_model", "") or "").strip()
        if active_model == mdl:
            remaining, _ = self._list_local_models("")
            first_ready = next((m["name"] for m in remaining if m["downloaded"]), "small")
            self.db.set_setting("rec_stt_model", first_ready)

        with self._lock:
            self._local_stt_install.update(
                {
                    "state": "idle",
                    "message": "",
                    "error": "",
                    "progress_pct": 0,
                }
            )
        return {
            "status": "success",
            "message": f"Model '{mdl}' berhasil dihapus ({freed_mb} MB dibebaskan).",
            "local_stt": self.get_local_stt_status(),
        }

    def _transcribe_faster_whisper(self, file_path: Path, *, language: str, model_name: str) -> str:
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except Exception as exc:
            raise RuntimeError(
                "faster-whisper belum terpasang. Buka Pengaturan Speech-to-Text lalu klik 'Pasang STT Lokal (1 Klik)'."
            ) from exc
        mdl_name = (model_name or "small").strip()
        if mdl_name not in ("tiny", "base", "small", "medium", "large-v3-turbo"):
            mdl_name = "small"
        with self._fw_lock:
            if self._fw_model is None or self._fw_model_name != mdl_name:
                self._fw_model = WhisperModel(
                    mdl_name,
                    device="cpu",
                    compute_type="int8",
                    download_root=str(self.stt_models_dir),
                )
                self._fw_model_name = mdl_name
            lang_arg = None if not language or language == "auto" else language
            segments, _info = self._fw_model.transcribe(
                str(file_path),
                language=lang_arg,
                beam_size=5,
                vad_filter=True,
            )
            return " ".join(seg.text.strip() for seg in segments if seg.text).strip()

    def _transcribe_openai_compatible(
        self,
        file_path: Path,
        *,
        endpoint: str,
        api_key: str,
        model: str,
        language: str,
    ) -> str:
        boundary = f"----XiaoDeskBoundary{secrets.token_hex(12)}"
        parts: list[bytes] = []

        def _add_field(name: str, val: str) -> None:
            parts.append(f"--{boundary}\r\n".encode("utf-8"))
            parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
            parts.append(val.encode("utf-8"))
            parts.append(b"\r\n")

        _add_field("model", model)
        if language and language != "auto":
            _add_field("language", language)
        _add_field("response_format", "json")

        ext = file_path.suffix.lower().lstrip(".")
        mime_map = {
            "ogg": "audio/ogg",
            "wav": "audio/wav",
            "webm": "audio/webm",
            "mp3": "audio/mpeg",
            "m4a": "audio/mp4",
        }
        mime = mime_map.get(ext, "application/octet-stream")
        parts.append(f"--{boundary}\r\n".encode("utf-8"))
        parts.append(
            f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n".encode("utf-8")
        )
        parts.append(file_path.read_bytes())
        parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

        body = b"".join(parts)
        req = urllib.request.Request(
            endpoint,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "XiaoDesk-Desktop/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:220]
            raise RuntimeError(f"STT HTTP {exc.code}: {detail}") from exc

        data = json.loads(raw)
        return str(data.get("text") or "").strip()

    def delete_recording(self, rec_id: str) -> bool:
        rec = self.db.delete_recording(rec_id)
        if not rec:
            return False
        fp = Path(rec.get("file_path") or "")
        try:
            if fp.is_file():
                fp.unlink()
        except Exception:
            pass
        return True
