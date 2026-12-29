"""Unified user-friendly data hub (Documents/XiaoDesk) for Output, Riwayat, and Log."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DEFAULT_HUB_NAME = "XiaoDesk"
_OUTPUT_SUBDIRS = ("PDF", "Excel", "Audit", "Docs", "Lainnya")
_SKIP_NAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})


def default_hub_dir() -> Path:
    """Return Documents/XiaoDesk (or override via XIAODESK_HOME_DIR)."""
    env_override = (os.environ.get("XIAODESK_HOME_DIR") or "").strip()
    if env_override:
        return Path(os.path.expandvars(os.path.expanduser(env_override))).resolve()
    docs = Path.home() / "Documents"
    base = docs if docs.is_dir() else Path.home()
    return (base / _DEFAULT_HUB_NAME).resolve()


def _expand_path(raw: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(raw.strip()))).resolve()


def resolve_hub_dir(config: dict[str, Any] | None = None) -> Path:
    cfg = config or {}
    raw = str(cfg.get("home_dir") or "").strip()
    return _expand_path(raw) if raw else default_hub_dir()


def resolve_output_dir(config: dict[str, Any] | None = None) -> Path:
    cfg = config or {}
    raw = str(cfg.get("output_dir") or "").strip()
    return _expand_path(raw) if raw else (resolve_hub_dir(cfg) / "Output")


def resolve_vault_dir(config: dict[str, Any] | None = None) -> Path:
    cfg = config or {}
    raw = str(cfg.get("vault_path") or "").strip()
    return _expand_path(raw) if raw else (resolve_hub_dir(cfg) / "Riwayat")


def resolve_log_dir(config: dict[str, Any] | None = None) -> Path:
    cfg = config or {}
    raw = str(cfg.get("log_dir") or "").strip()
    return _expand_path(raw) if raw else (resolve_hub_dir(cfg) / "Log")


def resolve_recordings_dir(config: dict[str, Any] | None = None) -> Path:
    cfg = config or {}
    raw = str(cfg.get("recordings_dir") or "").strip()
    return _expand_path(raw) if raw else (resolve_hub_dir(cfg) / "Recordings")


def ensure_user_hub(config: dict[str, Any] | None = None) -> dict[str, Path]:
    hub = resolve_hub_dir(config)
    output_dir = resolve_output_dir(config)
    vault_dir = resolve_vault_dir(config)
    log_dir = resolve_log_dir(config)
    recordings_dir = resolve_recordings_dir(config)
    for folder in (hub, output_dir, vault_dir, log_dir, recordings_dir):
        folder.mkdir(parents=True, exist_ok=True)
    for sub in _OUTPUT_SUBDIRS:
        (output_dir / sub).mkdir(parents=True, exist_ok=True)
    return {
        "home": hub,
        "output": output_dir,
        "vault": vault_dir,
        "logs": log_dir,
        "recordings": recordings_dir,
    }


def categorize_output_file(path: str | Path) -> str:
    p = Path(path)
    low_name = p.name.lower()
    ext = p.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp") and any(part.lower() == "screenshots" for part in p.parts):
        return "Screenshots"
    if "audit" in low_name:
        return "Audit"
    if ext == ".pdf":
        return "PDF"
    if ext in (".xlsx", ".xls", ".csv", ".ods", ".tsv"):
        return "Excel"
    if ext in (".md", ".docx", ".doc", ".txt", ".pptx", ".ppt", ".rtf", ".odt"):
        return "Docs"
    return "Lainnya"


def scan_output_files(output_dir: Path, *, limit: int = 120) -> list[dict[str, Any]]:
    """Scan generated files inside Output/ sorted newest first."""
    if not output_dir.is_dir():
        return []
    root = output_dir.resolve()
    items: list[tuple[float, dict[str, Any]]] = []
    for cur_root, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in files:
            if fname in _SKIP_NAMES or fname.startswith("."):
                continue
            full = Path(cur_root) / fname
            try:
                st = full.stat()
            except OSError:
                continue
            rel = str(full.relative_to(root)).replace("\\", "/")
            mod_dt = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).astimezone()
            items.append(
                (
                    st.st_mtime,
                    {
                        "name": fname,
                        "rel_path": rel,
                        "full_path": str(full),
                        "category": categorize_output_file(full),
                        "size_bytes": int(st.st_size),
                        "modified_at": mod_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                )
            )
    items.sort(key=lambda pair: pair[0], reverse=True)
    return [pair[1] for pair in items[: max(1, min(int(limit or 120), 500))]]


def copy_text_to_clipboard(text: str) -> bool:
    """Copy text to system clipboard using pyperclip with OS fallbacks."""
    payload = str(text or "")
    try:
        import pyperclip

        pyperclip.copy(payload)
        return True
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            subprocess.run(
                ["clip"],
                input=payload,
                text=True,
                encoding="utf-16le",
                check=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return True
        except Exception:
            pass
    elif sys.platform == "darwin" and shutil.which("pbcopy"):
        try:
            subprocess.run(["pbcopy"], input=payload, text=True, check=True)
            return True
        except Exception:
            pass
    return False


def open_in_file_manager(target: Path, *, select_file: bool = False) -> bool:
    """Open a folder or file cleanly using the OS default handler (no shell injection)."""
    resolved = target.resolve()
    if not resolved.exists():
        return False
    if sys.platform == "win32":
        if select_file and resolved.is_file():
            subprocess.Popen(["explorer", "/select,", str(resolved)])
        else:
            os.startfile(str(resolved))  # type: ignore[attr-defined]
        return True
    if sys.platform == "darwin":
        cmd = ["open", "-R", str(resolved)] if (select_file and resolved.is_file()) else ["open", str(resolved)]
        subprocess.Popen(cmd)
        return True
    return False
