"""Lightweight CPU, RAM, Disk, and XiaoDesk storage analyzer + safe cleanup helpers."""

from __future__ import annotations

import os
import shutil
import time
from collections import Counter
from pathlib import Path
from typing import Any

import psutil

from src.desktop_app.database import XiaoDeskDatabase


def _dir_size_and_count(root: Path, *, max_files: int = 6000) -> tuple[int, int]:
    """Safely measure total bytes and file count inside a folder (never reads file contents)."""
    if not root.exists():
        return 0, 0
    if root.is_file():
        try:
            return int(root.stat().st_size), 1
        except OSError:
            return 0, 0
    total_bytes = 0
    count = 0
    for cur_root, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != "node_modules"]
        for fname in files:
            count += 1
            try:
                total_bytes += int((Path(cur_root) / fname).stat().st_size)
            except OSError:
                pass
            if count >= max_files:
                return total_bytes, count
    return total_bytes, count


def collect_runtime_metrics() -> dict[str, Any]:
    """Snapshot CPU%, XiaoDesk RAM vs system RAM, and primary disk free/used."""
    proc = psutil.Process(os.getpid())
    proc_rss = int(proc.memory_info().rss)
    child_rss = 0
    try:
        for ch in proc.children(recursive=True):
            try:
                child_rss += int(ch.memory_info().rss)
            except Exception:
                pass
    except Exception:
        pass
    app_ram = proc_rss + child_rss
    vm = psutil.virtual_memory()
    cpu_sys = float(psutil.cpu_percent(interval=None))
    try:
        cpu_app = float(proc.cpu_percent(interval=None))
    except Exception:
        cpu_app = 0.0

    disk_root = str(Path.home().anchor or "/")
    disk = shutil.disk_usage(disk_root)
    return {
        "ts": int(time.time()),
        "cpu_system_pct": round(cpu_sys, 1),
        "cpu_app_pct": round(cpu_app, 1),
        "ram_app_bytes": app_ram,
        "ram_total_bytes": int(vm.total),
        "ram_used_bytes": int(vm.used),
        "ram_free_bytes": int(vm.available),
        "ram_used_pct": round(float(vm.percent), 1),
        "disk_root": disk_root,
        "disk_total_bytes": int(disk.total),
        "disk_used_bytes": int(disk.used),
        "disk_free_bytes": int(disk.free),
        "disk_used_pct": round((disk.used / disk.total) * 100.0, 1) if disk.total else 0.0,
    }


def collect_storage_report(
    *,
    hub_dir: Path,
    output_dir: Path,
    vault_dir: Path,
    log_dir: Path,
    db: XiaoDeskDatabase,
    wa_session_dir: Path | None = None,
) -> dict[str, Any]:
    """Build complete breakdown of XiaoDesk storage, top file types, largest files, and PC impact."""
    ext_counts: Counter[str] = Counter()
    ext_bytes: Counter[str] = Counter()
    largest_files: list[dict[str, Any]] = []
    buckets: dict[str, int] = {
        "PDF": 0,
        "DOCX": 0,
        "XLSX": 0,
        "PPTX": 0,
        "MD/TXT": 0,
        "Screenshots": 0,
        "Lainnya": 0,
    }

    if output_dir.is_dir():
        for cur_root, dirs, files in os.walk(output_dir):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fname in files:
                full = Path(cur_root) / fname
                try:
                    st = full.stat()
                except OSError:
                    continue
                size = int(st.st_size)
                ext = full.suffix.lower().lstrip(".") or "other"
                ext_counts[ext] += 1
                ext_bytes[ext] += size
                rel_low = str(full.relative_to(output_dir)).replace("\\", "/").lower()
                if "screenshots/" in rel_low or ext in ("png", "jpg", "jpeg", "webp"):
                    buckets["Screenshots"] += size
                elif ext == "pdf":
                    buckets["PDF"] += size
                elif ext in ("docx", "doc"):
                    buckets["DOCX"] += size
                elif ext in ("xlsx", "xls", "csv"):
                    buckets["XLSX"] += size
                elif ext in ("pptx", "ppt"):
                    buckets["PPTX"] += size
                elif ext in ("md", "txt"):
                    buckets["MD/TXT"] += size
                else:
                    buckets["Lainnya"] += size
                largest_files.append(
                    {
                        "name": fname,
                        "ext": ext,
                        "rel_path": str(full.relative_to(output_dir)).replace("\\", "/"),
                        "full_path": str(full),
                        "size_bytes": size,
                    }
                )

    largest_files.sort(key=lambda f: f["size_bytes"], reverse=True)
    db_bytes, _ = _dir_size_and_count(db.db_path)
    vault_bytes, vault_files = _dir_size_and_count(vault_dir)
    log_bytes, log_files = _dir_size_and_count(log_dir)
    wa_bytes, wa_files = _dir_size_and_count(wa_session_dir) if wa_session_dir else (0, 0)

    # Measure Ego Lite folder size ONLY (never inspect cookies/cache content!)
    from src.mcp.tools.skills.service import default_ego_user_data_dir

    ego_dir = default_ego_user_data_dir()
    ego_bytes, _ = _dir_size_and_count(ego_dir, max_files=3500) if ego_dir else (0, 0)

    categories = [
        {"name": "PDF", "bytes": buckets["PDF"]},
        {"name": "DOCX", "bytes": buckets["DOCX"]},
        {"name": "XLSX", "bytes": buckets["XLSX"]},
        {"name": "PPTX", "bytes": buckets["PPTX"]},
        {"name": "MD/TXT", "bytes": buckets["MD/TXT"]},
        {"name": "Screenshots", "bytes": buckets["Screenshots"]},
        {"name": "Lainnya", "bytes": buckets["Lainnya"]},
        {"name": "SQLite DB", "bytes": db_bytes},
        {"name": "Vault Obsidian", "bytes": vault_bytes},
        {"name": "Log Aktivitas", "bytes": log_bytes},
        {"name": "Sesi WA", "bytes": wa_bytes},
    ]
    xiaodesk_total = sum(c["bytes"] for c in categories)
    runtime = collect_runtime_metrics()
    pct_of_free = (xiaodesk_total / max(1, runtime["disk_free_bytes"])) * 100.0
    if xiaodesk_total < 200 * 1024 * 1024:
        impact = f"Sangat ringan ({_fmt_mb(xiaodesk_total)} — {pct_of_free:.3f}% dari sisa disk). Tidak membebani PC."
    elif xiaodesk_total < 1024 * 1024 * 1024:
        impact = f"Ringan ({_fmt_mb(xiaodesk_total)} — {pct_of_free:.2f}% dari sisa disk). Pertimbangkan bersihkan screenshot lama."
    else:
        impact = f"Cukup besar ({_fmt_mb(xiaodesk_total)} — {pct_of_free:.2f}% dari sisa disk). Disarankan jalankan pembersihan log/screenshot."

    top_exts = [
        {"ext": ext.upper(), "count": cnt, "bytes": ext_bytes[ext]}
        for ext, cnt in ext_counts.most_common(8)
    ]
    return {
        "runtime": runtime,
        "xiaodesk_total_bytes": xiaodesk_total,
        "ego_profile_bytes": ego_bytes,
        "categories": categories,
        "top_file_types": top_exts,
        "largest_files": largest_files[:10],
        "counts": {
            "vault_files": vault_files,
            "log_files": log_files,
            "wa_session_files": wa_files,
            **db.counts_summary(),
        },
        "impact_note": impact,
        "hub_dir": str(hub_dir),
    }


def _fmt_mb(num_bytes: int) -> str:
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024**3:
        return f"{num_bytes / (1024**2):.2f} MB"
    return f"{num_bytes / (1024**3):.2f} GB"


def clean_preview_screenshots(output_dir: Path, *, max_age_hours: int = 24) -> dict[str, Any]:
    """Delete only temporary preview/older screenshot files inside Output/Screenshots/."""
    shot_dir = (output_dir / "Screenshots").resolve()
    if not shot_dir.is_dir():
        return {"deleted_files": 0, "freed_bytes": 0}
    cutoff = time.time() - max(0, int(max_age_hours)) * 3600
    deleted = 0
    freed = 0
    for f in shot_dir.glob("*.png"):
        try:
            st = f.stat()
            if max_age_hours == 0 or st.st_mtime < cutoff:
                size = int(st.st_size)
                f.unlink()
                deleted += 1
                freed += size
        except OSError:
            continue
    return {"deleted_files": deleted, "freed_bytes": freed}
