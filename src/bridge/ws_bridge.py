"""Outbound WebSocket bridge to Xiaozhi Cloud MCP Endpoint with real connection verification."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import websockets

from src.logging import get_logger
from src.mcp.mcp_server import McpServer

logger = get_logger("ws_bridge")

_SENSITIVE_KEYS = frozenset({"token", "key", "secret", "auth", "access_token"})

StatusCallback = Callable[[str, str], None]


def validate_endpoint_url(url: str) -> tuple[bool, str]:
    """Validate basic ws:// or wss:// MCP endpoint URL format."""
    cleaned = (url or "").strip()
    if not cleaned:
        return False, "URL MCP Endpoint masih kosong. Silakan masukkan URL ws:// atau wss://."
    try:
        parts = urlsplit(cleaned)
    except Exception:
        return False, "Format URL tidak valid. Silakan masukkan ulang URL MCP Endpoint."
    if parts.scheme not in ("ws", "wss"):
        return (
            False,
            "URL harus diawali wss:// atau ws:// (contoh: wss://api.xiaozhi.me/mcp/?token=...).",
        )
    if not parts.netloc or not parts.hostname:
        return False, "Host server tidak ditemukan di URL. Silakan masukkan ulang URL MCP Endpoint."
    if any(ch.isspace() for ch in cleaned):
        return False, "URL tidak boleh mengandung spasi. Silakan masukkan ulang URL MCP Endpoint."
    return True, ""


def mask_endpoint_url(url: str) -> str:
    """Redact secret query parameters before printing endpoint URLs in logs."""
    try:
        parts = urlsplit(url)
        if not parts.query:
            return url
        redacted = [
            (k, "***" if k.lower() in _SENSITIVE_KEYS else v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(redacted), parts.fragment))
    except Exception:
        return "<invalid-endpoint-url>"


def format_connect_error(exc: BaseException) -> str:
    """Convert low-level WebSocket/network exceptions into clear Indonesian error text."""
    status_code = getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    if status_code is None and response is not None:
        status_code = getattr(response, "status_code", None)

    if status_code is not None:
        if status_code in (401, 403):
            return f"Server menolak koneksi (HTTP {status_code}). Token/izin tidak valid — silakan masukkan ulang."
        if status_code == 404:
            return f"Endpoint tidak ditemukan (HTTP {status_code}). Periksa URL — silakan masukkan ulang."
        return f"Server menolak koneksi (HTTP {status_code}). Silakan periksa & masukkan ulang URL."

    if isinstance(exc, websockets.exceptions.ConnectionClosed):
        rcvd = getattr(exc, "rcvd", None)
        if rcvd is not None:
            reason = (getattr(rcvd, "reason", "") or "").strip()
            code = getattr(rcvd, "code", None)
        else:
            reason = (getattr(exc, "reason", "") or "").strip()
            code = getattr(exc, "code", None)
        suffix = f" ({code}: {reason})" if reason else (f" (kode {code})" if code else "")
        return f"Koneksi langsung ditutup oleh server{suffix}. Periksa token & masukkan ulang URL."

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "Waktu koneksi habis (timeout). Server tidak merespons — silakan masukkan ulang atau coba lagi."

    err_name = exc.__class__.__name__
    msg = str(exc).strip()
    if "getaddrinfo" in msg.lower() or "name or service not known" in msg.lower():
        return "Domain server tidak ditemukan (DNS gagal). Periksa URL & koneksi internet."
    if "refused" in msg.lower():
        return "Koneksi ditolak oleh server. Pastikan server MCP aktif & URL benar."
    if "ssl" in err_name.lower() or "certificate" in msg.lower():
        return f"Verifikasi SSL/TLS gagal ({msg[:120]}). Periksa URL wss://."
    return f"Gagal terhubung ({err_name}: {msg[:140]}). Silakan masukkan ulang URL MCP Endpoint."


async def _verify_live_connection(
    ws: Any,
    *,
    verify_timeout: float = 5.0,
    settle_seconds: float = 0.35,
) -> str | None:
    """Confirm the WebSocket is truly alive: server answers ping or sends an MCP message and stays open.

    Returns the first incoming message text if one arrived during verification, else None.
    """
    recv_task = asyncio.create_task(ws.recv())
    ping_task: asyncio.Task[Any] | None = None
    try:
        try:
            ping_waiter = await ws.ping()
            ping_task = asyncio.create_task(asyncio.wait_for(ping_waiter, timeout=verify_timeout))
        except NotImplementedError:
            ping_task = None

        if ping_task is not None:
            done, pending = await asyncio.wait(
                {recv_task, ping_task},
                timeout=verify_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise TimeoutError("Server did not respond to WebSocket ping")

            if recv_task in done:
                msg = recv_task.result()
                return msg.decode("utf-8", errors="replace") if isinstance(msg, bytes) else str(msg)

            # ping_task completed: verify it succeeded (raises on close/timeout)
            ping_task.result()

            # Brief settle window to catch servers that reply ping then immediately kick invalid tokens.
            if settle_seconds > 0:
                done2, _ = await asyncio.wait({recv_task}, timeout=settle_seconds)
                if recv_task in done2:
                    msg = recv_task.result()
                    return msg.decode("utf-8", errors="replace") if isinstance(msg, bytes) else str(msg)
            return None

        # Fallback when ping isn't supported by a custom transport: wait settle window for message/close.
        done, _ = await asyncio.wait({recv_task}, timeout=max(0.5, settle_seconds))
        if recv_task in done:
            msg = recv_task.result()
            return msg.decode("utf-8", errors="replace") if isinstance(msg, bytes) else str(msg)
        return None
    finally:
        for task in (recv_task, ping_task):
            if task is not None and not task.done():
                task.cancel()
        pending = [t for t in (recv_task, ping_task) if t is not None]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def run_websocket_bridge(
    server: McpServer,
    endpoint_url: str,
    *,
    initial_backoff: float = 1.0,
    max_backoff: float = 30.0,
    fail_fast_initial: bool = False,
    open_timeout: float = 10.0,
    verify_timeout: float = 5.0,
    verify_settle_seconds: float = 0.35,
    on_status: StatusCallback | None = None,
) -> None:
    """Connect to Xiaozhi MCP Endpoint with optional fail-fast initial verification and auto-reconnect.

    Status states emitted via ``on_status(state, message)``:
    - ``"connecting"``: attempting initial connection and live verification
    - ``"connected"``: WebSocket handshake + ping/message + stability check passed
    - ``"reconnecting"``: previously connected, now retrying after drop
    - ``"error"``: invalid URL or initial connection failed (when ``fail_fast_initial=True``)
    - ``"disconnected"``: stopped cleanly via cancellation
    """

    def _emit(state: str, message: str) -> None:
        if on_status is not None:
            try:
                on_status(state, message)
            except Exception:
                pass

    valid, err = validate_endpoint_url(endpoint_url)
    if not valid:
        logger.error(err)
        _emit("error", err)
        return

    safe_url = mask_endpoint_url(endpoint_url)
    backoff = max(0.5, float(initial_backoff))
    max_wait = max(backoff, float(max_backoff))
    ever_connected = False

    while True:
        try:
            if ever_connected:
                logger.info("Reconnecting to Xiaozhi MCP endpoint: %s", safe_url)
                _emit("reconnecting", f"Menghubungkan ulang ke {safe_url}...")
            else:
                logger.info("Connecting to Xiaozhi MCP endpoint: %s", safe_url)
                _emit("connecting", f"Menghubungkan & memverifikasi {safe_url}...")

            async with websockets.connect(
                endpoint_url,
                open_timeout=open_timeout,
                ping_interval=20,
                ping_timeout=20,
                max_size=4 * 1024 * 1024,
            ) as ws:
                first_msg = await _verify_live_connection(
                    ws,
                    verify_timeout=verify_timeout,
                    settle_seconds=verify_settle_seconds,
                )
                ever_connected = True
                backoff = max(0.5, float(initial_backoff))
                logger.info(
                    "Verified live connection to Xiaozhi MCP endpoint (%d tools ready).",
                    len(server.tools),
                )
                _emit(
                    "connected",
                    f"Terhubung ke {safe_url} ({len(server.tools)} tool siap)",
                )

                send_lock = asyncio.Lock()
                active_tasks: set[asyncio.Task[None]] = set()

                async def _send(raw: str) -> None:
                    async with send_lock:
                        await ws.send(raw)

                server.set_send_callback(_send)

                async def _dispatch(raw_msg: str) -> None:
                    try:
                        await server.parse_message(raw_msg)
                    except Exception as exc:
                        logger.error("Failed to dispatch MCP message: %s", exc, exc_info=True)

                try:
                    if first_msg is not None:
                        t0 = asyncio.create_task(_dispatch(first_msg))
                        active_tasks.add(t0)
                        t0.add_done_callback(active_tasks.discard)

                    async for message in ws:
                        if isinstance(message, bytes):
                            message = message.decode("utf-8", errors="replace")
                        task = asyncio.create_task(_dispatch(message))
                        active_tasks.add(task)
                        task.add_done_callback(active_tasks.discard)
                finally:
                    server.set_send_callback(None)
                    for task in list(active_tasks):
                        task.cancel()
                    if active_tasks:
                        await asyncio.gather(*active_tasks, return_exceptions=True)

                logger.warning("WebSocket closed by remote endpoint.")
                _emit("reconnecting", "Koneksi ditutup oleh server. Mencoba menghubungkan ulang...")
        except asyncio.CancelledError:
            logger.info("WebSocket bridge shutting down.")
            _emit("disconnected", "Koneksi diputuskan.")
            raise
        except Exception as exc:
            friendly = format_connect_error(exc)
            if fail_fast_initial and not ever_connected:
                logger.error("Initial connection failed: %s", friendly)
                _emit("error", friendly)
                return
            jitter = random.uniform(0.0, min(1.0, backoff * 0.25))
            wait_s = min(max_wait, backoff + jitter)
            logger.warning("Connection error (%s). Reconnecting in %.1fs...", exc, wait_s)
            _emit("reconnecting", f"{friendly} Mencoba ulang dalam {wait_s:.1f} detik...")
            await asyncio.sleep(wait_s)
            backoff = min(max_wait, backoff * 2.0)
