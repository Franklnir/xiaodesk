"""Security primitives: correlation IDs, Windows DPAPI secret encryption, CSRF tokens, and path sandboxing."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import os
import secrets
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Iterable

from src.mcp.tools.memory.service import redact_secrets

ID_PREFIXES = (
    "req",   # HTTP/UI API request
    "wf",    # Automation workflow
    "nd",    # Workflow node
    "ed",    # Workflow edge (arrow)
    "run",   # Workflow execution run
    "stp",   # Single node step inside a run
    "file",  # Generated output file
    "wa",    # WhatsApp output delivery
    "log",   # Tool/audit log row
    "rec",   # Voice recording session
)

_DPAPI_PREFIX = "dpapi:"
_B64_PREFIX = "b64:"
MAX_NODE_PROMPT_CHARS = 250


def new_id(prefix: str = "req") -> str:
    """Generate a compact traceable correlation ID like 'req_9f2a1c4b'."""
    clean = prefix.strip().lower().rstrip("_")
    if clean not in ID_PREFIXES:
        clean = "req"
    return f"{clean}_{secrets.token_hex(4)}"


def new_session_token() -> str:
    """Generate a cryptographically secure per-launch API CSRF/session token."""
    return secrets.token_urlsafe(32)


def constant_time_equal(a: str, b: str) -> bool:
    return secrets.compare_digest(str(a or "").encode("utf-8"), str(b or "").encode("utf-8"))


def clamp_prompt(text: str, max_chars: int = MAX_NODE_PROMPT_CHARS) -> str:
    """Normalize and cap node prompt length so runs stay snappy and token-light."""
    raw = str(text or "").strip()
    if len(raw) <= max_chars:
        return raw
    return raw[:max_chars].rstrip()


def mask_secret_preview(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) <= 6:
        return "***"
    return f"{raw[:3]}***{raw[-2:]}"


def safe_log_text(text: str, max_len: int = 400) -> str:
    return redact_secrets(str(text or "")).strip()[:max_len]


# --- Windows DPAPI encryption (bound to current Windows user account) ---

class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_protect_win32(raw_bytes: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
    in_blob = _DataBlob(len(raw_bytes), in_buf)
    out_blob = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "XiaoDeskSecret",
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("DPAPI CryptProtectData gagal.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect_win32(enc_bytes: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(enc_bytes, len(enc_bytes))
    in_blob = _DataBlob(len(enc_bytes), in_buf)
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("DPAPI CryptUnprotectData gagal.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret using Windows DPAPI (falls back to marked base64 off-Windows)."""
    raw = str(plaintext or "")
    if not raw:
        return ""
    data = raw.encode("utf-8")
    if sys.platform == "win32":
        enc = _dpapi_protect_win32(data)
        return _DPAPI_PREFIX + base64.b64encode(enc).decode("ascii")
    return _B64_PREFIX + base64.b64encode(data).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a secret previously encrypted by encrypt_secret()."""
    raw = str(ciphertext or "").strip()
    if not raw:
        return ""
    if raw.startswith(_DPAPI_PREFIX):
        if sys.platform != "win32":
            return ""
        blob = base64.b64decode(raw[len(_DPAPI_PREFIX) :].encode("ascii"))
        return _dpapi_unprotect_win32(blob).decode("utf-8", errors="replace")
    if raw.startswith(_B64_PREFIX):
        blob = base64.b64decode(raw[len(_B64_PREFIX) :].encode("ascii"))
        return blob.decode("utf-8", errors="replace")
    return raw


def is_path_within(candidate: Path, allowed_roots: Iterable[Path]) -> bool:
    """Return True strictly when resolved candidate sits inside one of allowed_roots."""
    try:
        resolved = candidate.resolve()
    except OSError:
        return False
    for root in allowed_roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def resolve_whitelisted_path(raw_path: str, allowed_roots: Iterable[Path]) -> Path:
    """Resolve user/node path strictly inside whitelisted folders (blocks traversal)."""
    text = (raw_path or "").strip()
    if not text:
        raise ValueError("Path folder/file tidak boleh kosong.")
    expanded = os.path.expandvars(os.path.expanduser(text))
    cand = Path(expanded)
    if not cand.is_absolute():
        roots_list = [Path(r).resolve() for r in allowed_roots]
        matched = None
        for root in roots_list:
            trial = (root / cand).resolve()
            if is_path_within(trial, roots_list) and trial.exists():
                matched = trial
                break
        if matched is None:
            raise ValueError(f"Path '{raw_path}' tidak ditemukan di folder yang diizinkan.")
        return matched
    resolved = cand.resolve()
    if not is_path_within(resolved, allowed_roots):
        raise ValueError(
            f"Akses ditolak: '{raw_path}' berada di luar Folder Whitelist. Tambahkan dulu di Pengaturan & Keamanan."
        )
    if not resolved.exists():
        raise ValueError(f"Folder/file tidak ditemukan: {raw_path}")
    return resolved


def sanitize_filename(name: str, default_stem: str = "xiaodesk_output", ext: str = ".txt") -> str:
    """Sanitize filename to a safe basename with the expected extension."""
    import re

    clean_ext = ext if ext.startswith(".") else f".{ext}"
    base = Path(str(name or "").strip()).stem or default_stem
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", base).strip("._-") or default_stem
    return f"{safe[:80]}{clean_ext.lower()}"


def sha256_short(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def set_windows_autostart(enabled: bool, command_line: str) -> tuple[bool, str]:
    """Toggle Windows HKCU Run registry entry for XiaoDesk Desktop App."""
    if sys.platform != "win32":
        return False, "Auto-start registry hanya tersedia di Windows."
    import winreg

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    value_name = "XiaoDeskDesktop"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, command_line)
                return True, "Auto-start Windows diaktifkan."
            try:
                winreg.DeleteValue(key, value_name)
            except FileNotFoundError:
                pass
            return True, "Auto-start Windows dinonaktifkan."
    except OSError as exc:
        return False, f"Gagal memperbarui auto-start: {exc}"


def get_windows_autostart() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "XiaoDeskDesktop")
            return bool(str(val or "").strip())
    except OSError:
        return False
