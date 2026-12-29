"""Git-based version & conditional update checker for XiaoDesk Desktop."""

from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from src.constants.system import SystemConstants

_SUBPROCESS_KW = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_CACHE_TTL = 180.0


def _git(repo_root: Path, *args: str, timeout: float = 8.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        **_SUBPROCESS_KW,
    )


def _extract_version(py_text: str) -> str:
    m = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', py_text or "")
    return m.group(1).strip() if m else ""


def check_for_update(repo_root: Path, *, fetch: bool = True, force: bool = False) -> dict[str, Any]:
    """Check whether remote origin/main is ahead of local HEAD. Never raises on offline PCs."""
    root = Path(repo_root).resolve()
    cur_ver = SystemConstants.APP_VERSION
    base: dict[str, Any] = {
        "current_version": cur_ver,
        "latest_version": cur_ver,
        "commit_local": "",
        "behind_count": 0,
        "update_available": False,
        "latest_message": "",
        "checked_ok": False,
        "note": "",
    }
    if not (root / ".git").exists():
        base["note"] = "Folder instalasi bukan repo git."
        return base

    with _CACHE_LOCK:
        if not force and _CACHE["data"] is not None and (time.time() - _CACHE["ts"]) < _CACHE_TTL:
            return dict(_CACHE["data"])

    try:
        head_res = _git(root, "rev-parse", "--short", "HEAD", timeout=5.0)
        if head_res.returncode == 0:
            base["commit_local"] = head_res.stdout.strip()

        branch_res = _git(root, "rev-parse", "--abbrev-ref", "HEAD", timeout=5.0)
        branch = branch_res.stdout.strip() if branch_res.returncode == 0 else "main"
        if branch == "HEAD" or not branch:
            branch = "main"

        if fetch:
            fetch_res = _git(root, "fetch", "--quiet", "origin", branch, timeout=7.0)
            if fetch_res.returncode != 0:
                base["note"] = "Tidak dapat memeriksa pembaruan (offline/jaringan)."
                with _CACHE_LOCK:
                    _CACHE["ts"] = time.time()
                    _CACHE["data"] = dict(base)
                return base

        cnt_res = _git(root, "rev-list", f"HEAD..origin/{branch}", "--count", timeout=5.0)
        if cnt_res.returncode == 0:
            behind = int((cnt_res.stdout or "0").strip() or 0)
            base["behind_count"] = max(0, behind)
            base["update_available"] = behind > 0
            base["checked_ok"] = True

        if base["update_available"]:
            msg_res = _git(root, "log", "-1", "--format=%s", f"origin/{branch}", timeout=5.0)
            if msg_res.returncode == 0:
                base["latest_message"] = msg_res.stdout.strip()[:140]
            ver_res = _git(root, "show", f"origin/{branch}:src/constants/system.py", timeout=5.0)
            if ver_res.returncode == 0:
                rem_ver = _extract_version(ver_res.stdout)
                if rem_ver:
                    base["latest_version"] = rem_ver
    except Exception as exc:
        base["note"] = f"Cek update dilewati: {str(exc)[:100]}"

    with _CACHE_LOCK:
        _CACHE["ts"] = time.time()
        _CACHE["data"] = dict(base)
    return base


def apply_update(repo_root: Path) -> dict[str, Any]:
    """Pull fast-forward updates and refresh dependencies if requirements changed."""
    root = Path(repo_root).resolve()
    if not (root / ".git").exists():
        return {"status": "error", "message": "Folder bukan repo git."}
    try:
        before_req = ""
        for fname in ("requirements.txt", "requirements-desktop.txt"):
            p = root / fname
            if p.is_file():
                before_req += p.read_text(encoding="utf-8", errors="ignore")

        pull_res = _git(root, "pull", "--ff-only", timeout=45.0)
        if pull_res.returncode != 0:
            return {
                "status": "error",
                "message": f"Update gagal (git pull): {(pull_res.stderr or pull_res.stdout).strip()[:240]}",
            }

        after_req = ""
        for fname in ("requirements.txt", "requirements-desktop.txt"):
            p = root / fname
            if p.is_file():
                after_req += p.read_text(encoding="utf-8", errors="ignore")

        deps_updated = False
        if after_req != before_req:
            for fname in ("requirements.txt", "requirements-desktop.txt"):
                req_p = root / fname
                if req_p.is_file():
                    subprocess.run(
                        [sys.executable, "-m", "pip", "install", "--quiet", "-r", str(req_p)],
                        cwd=str(root),
                        timeout=180,
                        **_SUBPROCESS_KW,
                    )
            deps_updated = True

        with _CACHE_LOCK:
            _CACHE["ts"] = 0.0
            _CACHE["data"] = None

        return {
            "status": "success",
            "deps_updated": deps_updated,
            "restart_required": True,
            "message": "Update berhasil diterapkan! Tutup lalu buka ulang XiaoDesk Desktop untuk memakai versi terbaru.",
        }
    except Exception as exc:
        return {"status": "error", "message": f"Update gagal: {exc}"}
