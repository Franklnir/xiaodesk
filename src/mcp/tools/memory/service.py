"""Lightweight Obsidian-compatible Markdown vault, habit profiling, and failure learning."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.logging import get_logger
from src.utils.common_utils import atomic_write_text
from src.utils.resource_finder import get_log_dir, get_user_data_dir
from src.utils.user_hub import resolve_output_dir, scan_output_files

logger = get_logger("memory")

_ALLOWED_FOLDERS = frozenset({"notes", "sessions", "lessons"})
_MAX_DAILY_BYTES = 200_000
_MAX_RECENT_WEBSITES = 60
_MAX_ENTITY_ITEMS = 120
_MAX_PATTERNS = 250
_MAX_READ_CHARS = 16_000
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_TAG_RE = re.compile(r"[^a-z0-9_-]+")
_SECRET_KV_RE = re.compile(
    r"(?i)((?:token|access_token|api_key|apikey|password|passwd|secret|auth|key)\s*[=:]\s*)([^\s&,\"';}]+)"
)
_SECRET_PREFIX_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{12,}|AIza[0-9A-Za-z_\-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9\-]{12,}|AQ\.[A-Za-z0-9_\-]{20,})\b"
)
_BEARER_RE = re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._\-]+)")


def redact_secrets(text: str) -> str:
    """Mask tokens, passwords, and API keys before persisting memory or logs."""
    raw = str(text or "")
    if not raw:
        return ""
    raw = _BEARER_RE.sub(r"\1***", raw)
    raw = _SECRET_KV_RE.sub(r"\1***", raw)
    raw = _SECRET_PREFIX_RE.sub("***", raw)
    return raw


def _now_local() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def _fmt_ts(dt: datetime | None = None) -> str:
    cur = dt or _now_local()
    return cur.strftime("%Y-%m-%d %H:%M:%S")


def _fmt_date(dt: datetime | None = None) -> str:
    cur = dt or _now_local()
    return cur.strftime("%Y-%m-%d")


def _fmt_time(dt: datetime | None = None) -> str:
    cur = dt or _now_local()
    return cur.strftime("%H:%M:%S")


def _day_bucket(dt: datetime | None = None) -> str:
    hour = (dt or _now_local()).hour
    if 5 <= hour < 12:
        return "pagi"
    if 12 <= hour < 17:
        return "siang"
    if 17 <= hour < 20:
        return "sore"
    return "malam"


def _slugify(title: str, fallback: str = "note") -> str:
    slug = _SLUG_RE.sub("-", (title or "").strip().lower()).strip("-")
    return (slug[:60] or fallback)


def _normalize_tags(tags: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,;\s]+", str(tags or "")):
        cleaned = _TAG_RE.sub("", part.strip().lstrip("#").lower())
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out[:12]


def _extract_target_for_fingerprint(tool_name: str, arguments: dict[str, Any]) -> str:
    for key in (
        "url",
        "target",
        "app_name",
        "app_or_title",
        "window",
        "path",
        "command",
        "name",
        "query",
        "root_selector",
        "action",
    ):
        val = arguments.get(key)
        if val is not None and str(val).strip():
            return f"{key}={redact_secrets(str(val).strip())[:100]}"
    return ""


def _build_fingerprint(tool_name: str, arguments: dict[str, Any]) -> tuple[str, str]:
    target_label = _extract_target_for_fingerprint(tool_name, arguments)
    sig_parts = [tool_name]
    if tool_name == "ego.act":
        sig_parts.append(str(arguments.get("action") or "").strip().lower())
    if target_label:
        sig_parts.append(target_label)
    else:
        safe_args = {
            k: ("***" if any(s in k.lower() for s in ("token", "pass", "secret", "key")) else v)
            for k, v in sorted(arguments.items())
            if isinstance(v, (str, int, float, bool))
        }
        sig_parts.append(redact_secrets(json.dumps(safe_args, ensure_ascii=False))[:120])
    human = " | ".join(p for p in sig_parts if p)
    digest = hashlib.sha1(human.lower().encode("utf-8", errors="replace")).hexdigest()[:12]
    return digest, human[:160]


def _safe_yaml_str(val: str) -> str:
    return json.dumps(redact_secrets(str(val or "")).replace("\n", " ").strip(), ensure_ascii=False)


class MemoryVaultService:
    """Manages an Obsidian-compatible Markdown vault + automatic learning/habit state."""

    def __init__(
        self,
        *,
        vault_dir: Path | None = None,
        log_dir: Path | None = None,
        output_dir: Path | None = None,
        skill_memory: Any = None,
        agent_orchestrator: Any = None,
    ) -> None:
        self._vault_dir = Path(vault_dir) if vault_dir is not None else (get_user_data_dir() / "vault")
        self._log_dir = Path(log_dir) if log_dir is not None else get_log_dir()
        self._output_dir = Path(output_dir) if output_dir is not None else resolve_output_dir()
        self._skill_memory = skill_memory
        self._agent_orchestrator = agent_orchestrator
        self._lock = threading.RLock()
        self._state_path = self._vault_dir / ".state" / "learning_stats.json"
        self._ensure_layout()

    @property
    def vault_dir(self) -> Path:
        return self._vault_dir

    @property
    def output_dir(self) -> Path:
        return self._output_dir

    def set_agent_orchestrator(self, orchestrator: Any) -> None:
        self._agent_orchestrator = orchestrator

    def set_skill_memory(self, skill_memory: Any) -> None:
        self._skill_memory = skill_memory

    def _ensure_layout(self) -> None:
        for sub in ("daily", "sessions", "browser", "files", "profile", "lessons", "notes", ".state"):
            (self._vault_dir / sub).mkdir(parents=True, exist_ok=True)
        index_path = self._vault_dir / "_INDEX.md"
        if not index_path.is_file():
            self._write_index(self._load_state())

    def _default_state(self) -> dict[str, Any]:
        return {
            "tools": {},
            "patterns": {},
            "websites": {},
            "apps": {},
            "files": {},
            "recent_actions": [],
            "time_buckets": {"pagi": 0, "siang": 0, "sore": 0, "malam": 0},
        }

    def _load_state(self) -> dict[str, Any]:
        with self._lock:
            if not self._state_path.is_file():
                return self._default_state()
            try:
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    return self._default_state()
                base = self._default_state()
                for k, v in base.items():
                    if isinstance(raw.get(k), type(v)):
                        base[k] = raw[k]
                return base
            except Exception as exc:
                logger.warning("Failed to read learning state: %s", exc)
                return self._default_state()

    def _save_state(self, state: dict[str, Any]) -> None:
        with self._lock:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                self._state_path,
                json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            )

    def _resolve_vault_path(self, rel_path: str) -> Path:
        raw = (rel_path or "").strip().replace("\\", "/").lstrip("/")
        if not raw:
            raise ValueError("Path catatan tidak boleh kosong.")
        if raw.startswith(".") or "/." in raw:
            raise ValueError("Akses ke folder internal vault tidak diizinkan.")
        vault_root = self._vault_dir.resolve()
        candidate = (vault_root / raw).resolve()
        try:
            candidate.relative_to(vault_root)
        except ValueError as exc:
            raise ValueError("Path catatan tidak valid (di luar folder vault).") from exc
        if candidate.suffix.lower() != ".md":
            candidate = candidate.with_suffix(".md")
        return candidate

    def _trim_dict_by_recency(self, table: dict[str, dict[str, Any]], max_items: int) -> dict[str, dict[str, Any]]:
        if len(table) <= max_items:
            return table
        ordered = sorted(
            table.items(),
            key=lambda kv: (float(kv[1].get("last_ts") or 0), int(kv[1].get("count") or 0)),
            reverse=True,
        )[:max_items]
        return dict(ordered)

    def _append_daily(self, line: str, dt: datetime | None = None) -> None:
        cur = dt or _now_local()
        day = _fmt_date(cur)
        path = self._vault_dir / "daily" / f"{day}.md"
        safe_line = redact_secrets(line).replace("\r", " ").strip()
        if not safe_line:
            return
        with self._lock:
            if not path.is_file():
                header = (
                    "---\n"
                    f"date: {day}\n"
                    f"type: daily-log\n"
                    f"tags: [xiaozhi, daily]\n"
                    "---\n\n"
                    f"# Log Aktivitas {day}\n\n"
                )
                path.write_text(header, encoding="utf-8")
            with path.open("a", encoding="utf-8") as fh:
                fh.write(safe_line + "\n")
            # Rotate gently so daily markdown always stays lightweight in Obsidian.
            if path.stat().st_size > _MAX_DAILY_BYTES:
                content = path.read_text(encoding="utf-8", errors="replace")
                lines = content.splitlines()
                head = lines[:8]
                tail = lines[-350:]
                trimmed = "\n".join(head + ["", "_(entri lama diringkas agar log tetap ringan)_", ""] + tail) + "\n"
                atomic_write_text(path, trimmed)

    def _bump_entity(
        self,
        table: dict[str, dict[str, Any]],
        key: str,
        *,
        label: str,
        target: str,
        success: bool,
        now_dt: datetime,
        now_epoch: float,
        extra: dict[str, Any] | None = None,
    ) -> None:
        k = (key or "").strip().lower()[:180]
        if not k:
            return
        rec = table.get(k) or {
            "label": "",
            "target": "",
            "count": 0,
            "success_count": 0,
            "fail_count": 0,
            "last_used_at": "",
            "last_ts": 0.0,
        }
        if label:
            rec["label"] = redact_secrets(label)[:120]
        if target:
            rec["target"] = redact_secrets(target)[:200]
        rec["count"] = int(rec.get("count") or 0) + 1
        if success:
            rec["success_count"] = int(rec.get("success_count") or 0) + 1
        else:
            rec["fail_count"] = int(rec.get("fail_count") or 0) + 1
        rec["last_used_at"] = _fmt_ts(now_dt)
        rec["last_ts"] = now_epoch
        if extra:
            for ek, ev in extra.items():
                if ev:
                    rec[ek] = redact_secrets(str(ev))[:160]
        table[k] = rec

    def _extract_entities(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        parsed_result: Any,
        *,
        success: bool,
        now_dt: datetime,
        now_epoch: float,
        state: dict[str, Any],
    ) -> tuple[bool, bool]:
        """Track websites, apps, and files automatically. Returns (web_changed, habits_changed)."""
        web_changed = False
        habits_changed = False
        inner = _unwrap_result_payload(parsed_result)

        if tool_name in ("ego.open", "ego.act", "ego.snapshot", "ego.inspect_dom"):
            url = str(inner.get("url") or arguments.get("url") or "").strip()
            title = str(inner.get("title") or "").strip()
            if url.startswith(("http://", "https://")):
                self._bump_entity(
                    state["websites"],
                    url.split("?", 1)[0].rstrip("/") or url,
                    label=title or url,
                    target=url,
                    success=success,
                    now_dt=now_dt,
                    now_epoch=now_epoch,
                )
                state["websites"] = self._trim_dict_by_recency(state["websites"], _MAX_RECENT_WEBSITES)
                web_changed = True
                habits_changed = True

        elif tool_name in ("self.application.launch", "self.application.kill"):
            app_name = str(arguments.get("app_name") or "").strip()
            if app_name:
                self._bump_entity(
                    state["apps"],
                    app_name,
                    label=app_name,
                    target=app_name,
                    success=success,
                    now_dt=now_dt,
                    now_epoch=now_epoch,
                )
                state["apps"] = self._trim_dict_by_recency(state["apps"], _MAX_ENTITY_ITEMS)
                habits_changed = True

        elif tool_name == "desktop.focus_window":
            win = str(arguments.get("app_or_title") or inner.get("title") or "").strip()
            if win:
                self._bump_entity(
                    state["apps"],
                    win,
                    label=win,
                    target=win,
                    success=success,
                    now_dt=now_dt,
                    now_epoch=now_epoch,
                )
                state["apps"] = self._trim_dict_by_recency(state["apps"], _MAX_ENTITY_ITEMS)
                habits_changed = True

        elif tool_name in ("dev.read_file", "dev.write_file", "dev.edit_file", "desktop.open_file"):
            file_path = str(arguments.get("path") or "").strip()
            if file_path:
                self._bump_entity(
                    state["files"],
                    file_path,
                    label=Path(file_path).name or file_path,
                    target=file_path,
                    success=success,
                    now_dt=now_dt,
                    now_epoch=now_epoch,
                )
                state["files"] = self._trim_dict_by_recency(state["files"], _MAX_ENTITY_ITEMS)
                habits_changed = True

        return web_changed, habits_changed

    def record_tool_event(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None,
        *,
        success: bool,
        duration_ms: int = 0,
        error: str = "",
        summary: str = "",
        parsed_result: Any = None,
    ) -> str | None:
        """Record any MCP tool call, update habit & reliability metrics, and return optional anti-repeat warning."""
        if not tool_name or tool_name.startswith("memory."):
            return None

        args = arguments if isinstance(arguments, dict) else {}
        now_dt = _now_local()
        now_epoch = now_dt.timestamp()
        ts_str = _fmt_ts(now_dt)
        safe_err = redact_secrets(error)[:220]
        safe_sum = redact_secrets(summary)[:200]
        warning: str | None = None

        with self._lock:
            state = self._load_state()

            # 1) Per-tool reliability metrics
            t_rec = state["tools"].get(tool_name) or {
                "calls": 0,
                "success_count": 0,
                "fail_count": 0,
                "total_ms": 0,
                "last_used_at": "",
                "last_error": "",
            }
            t_rec["calls"] = int(t_rec.get("calls") or 0) + 1
            t_rec["total_ms"] = int(t_rec.get("total_ms") or 0) + max(0, int(duration_ms))
            t_rec["last_used_at"] = ts_str
            if success:
                t_rec["success_count"] = int(t_rec.get("success_count") or 0) + 1
            else:
                t_rec["fail_count"] = int(t_rec.get("fail_count") or 0) + 1
                if safe_err:
                    t_rec["last_error"] = safe_err
            t_rec["success_rate_pct"] = round(
                (t_rec["success_count"] / max(1, t_rec["calls"])) * 100.0, 1
            )
            t_rec["avg_ms"] = int(t_rec["total_ms"] / max(1, t_rec["calls"]))
            state["tools"][tool_name] = t_rec

            # 2) Pattern failure & recovery tracking ("jangan diulang!")
            fp, human_fp = _build_fingerprint(tool_name, args)
            p_rec = state["patterns"].get(fp) or {
                "pattern": human_fp,
                "tool": tool_name,
                "success_count": 0,
                "fail_count": 0,
                "consecutive_fails": 0,
                "last_error": "",
                "last_used_at": "",
                "last_ts": 0.0,
                "recovered_count": 0,
            }
            p_rec["pattern"] = human_fp
            p_rec["last_used_at"] = ts_str
            p_rec["last_ts"] = now_epoch
            lessons_changed = False
            if success:
                if int(p_rec.get("consecutive_fails") or 0) >= 1:
                    p_rec["recovered_count"] = int(p_rec.get("recovered_count") or 0) + 1
                    lessons_changed = True
                p_rec["success_count"] = int(p_rec.get("success_count") or 0) + 1
                p_rec["consecutive_fails"] = 0
            else:
                p_rec["fail_count"] = int(p_rec.get("fail_count") or 0) + 1
                p_rec["consecutive_fails"] = int(p_rec.get("consecutive_fails") or 0) + 1
                if safe_err:
                    p_rec["last_error"] = safe_err
                if p_rec["consecutive_fails"] >= 2:
                    lessons_changed = True
                    warning = (
                        f"[Auto-Learn Warning] Pola '{human_fp}' sudah gagal "
                        f"{p_rec['consecutive_fails']} kali berturut-turut"
                        + (f" ({safe_err[:120]})" if safe_err else "")
                        + ". JANGAN ulangi cara yang sama — coba selector/pendekatan alternatif, "
                        "periksa ego.inspect_dom (bila di browser), atau cek skills.find / memory.get_recent."
                    )
            state["patterns"][fp] = p_rec
            state["patterns"] = self._trim_dict_by_recency(state["patterns"], _MAX_PATTERNS)

            # 3) Time-of-day usage bucket
            bucket = _day_bucket(now_dt)
            state["time_buckets"][bucket] = int(state["time_buckets"].get(bucket) or 0) + 1

            # 4) Auto-profile websites, apps, files
            web_changed, habits_changed = self._extract_entities(
                tool_name,
                args,
                parsed_result,
                success=success,
                now_dt=now_dt,
                now_epoch=now_epoch,
                state=state,
            )

            # 5) Rolling recent actions list
            state["recent_actions"].append(
                {
                    "ts": ts_str,
                    "tool": tool_name,
                    "status": "ok" if success else "fail",
                    "duration_ms": max(0, int(duration_ms)),
                    "summary": safe_sum or safe_err or "",
                }
            )
            state["recent_actions"] = state["recent_actions"][-30:]

            self._save_state(state)

            mark = "OK" if success else "GAGAL"
            detail = f" — {safe_sum}" if safe_sum else (f" — {safe_err}" if safe_err else "")
            self._append_daily(
                f"- `{_fmt_time(now_dt)}` [{mark}] `{tool_name}` ({max(0, int(duration_ms))} ms){detail}",
                dt=now_dt,
            )

            if web_changed:
                self._write_browser_recent(state)
            if tool_name in ("dev.write_file", "dev.edit_file", "dev.run_command"):
                self._write_output_recent()
            if habits_changed or t_rec["calls"] % 5 == 0:
                self._write_habits(state)
            if lessons_changed:
                self._write_auto_lessons(state)
            self._write_index(state)

        return warning

    def _write_output_recent(self) -> None:
        files = scan_output_files(self._output_dir, limit=40)
        lines = [
            "---",
            f"updated: {_fmt_ts()}",
            "type: output-files",
            "tags: [xiaozhi, output, files]",
            "---",
            "",
            "# Daftar File Buatan Xiaozhi",
            "",
            f"Folder utama: `{self._output_dir}`",
            "",
        ]
        if not files:
            lines.append("- _(belum ada file di folder Output)_")
        else:
            lines.append("| Diubah | Kategori | Nama File | Path |")
            lines.append("| :--- | :---: | :--- | :--- |")
            for f in files:
                name = str(f["name"]).replace("|", "\\|")
                fp = str(f["full_path"]).replace("|", "\\|")
                lines.append(f"| {f['modified_at']} | {f['category']} | {name} | `{fp}` |")
        lines.append("")
        atomic_write_text(self._vault_dir / "files" / "recent.md", "\n".join(lines))

    def _write_browser_recent(self, state: dict[str, Any]) -> None:
        items = sorted(
            state["websites"].values(),
            key=lambda x: (float(x.get("last_ts") or 0), int(x.get("count") or 0)),
            reverse=True,
        )[:40]
        lines = [
            "---",
            f"updated: {_fmt_ts()}",
            "type: browser-history",
            "tags: [xiaozhi, browser]",
            "---",
            "",
            "# Riwayat Browser Terbaru",
            "",
            "| Terakhir | Kunjungan | Judul | URL |",
            "| :--- | :---: | :--- | :--- |",
        ]
        for it in items:
            title = str(it.get("label") or "").replace("|", "\\|")[:60]
            url = str(it.get("target") or "").replace("|", "\\|")[:120]
            lines.append(
                f"| {it.get('last_used_at', '')} | {it.get('count', 0)}x | {title} | {url} |"
            )
        atomic_write_text(self._vault_dir / "browser" / "recent.md", "\n".join(lines) + "\n")

    def _write_habits(self, state: dict[str, Any]) -> None:
        def _top_rows(table: dict[str, dict[str, Any]], limit: int = 10) -> list[str]:
            ranked = sorted(
                table.values(),
                key=lambda x: (int(x.get("count") or 0), float(x.get("last_ts") or 0)),
                reverse=True,
            )[:limit]
            if not ranked:
                return ["- _(belum ada data)_"]
            rows: list[str] = []
            for r in ranked:
                sc = int(r.get("success_count") or 0)
                cnt = int(r.get("count") or 0)
                rows.append(
                    f"- **{r.get('label', '')}** ({cnt}x, berhasil {sc}/{cnt}) — terakhir `{r.get('last_used_at', '')}`"
                )
            return rows

        tb = state.get("time_buckets") or {}
        tool_ranked = sorted(
            state["tools"].items(),
            key=lambda kv: (int(kv[1].get("calls") or 0), float(kv[1].get("success_rate_pct") or 0)),
            reverse=True,
        )[:12]
        tool_lines = [
            f"- `{name}`: {rec['success_count']}/{rec['calls']} berhasil ({rec['success_rate_pct']}%, rata-rata {rec['avg_ms']} ms)"
            for name, rec in tool_ranked
        ] or ["- _(belum ada data)_"]

        lines = [
            "---",
            f"updated: {_fmt_ts()}",
            "type: user-profile",
            "tags: [xiaozhi, habits, profile]",
            "---",
            "",
            "# Profil Kebiasaan & Reliabilitas",
            "",
            "## Website Paling Sering Dibuka",
            *_top_rows(state["websites"]),
            "",
            "## Aplikasi & Jendela Paling Sering Dipakai",
            *_top_rows(state["apps"]),
            "",
            "## File / Proyek Paling Sering Disentuh",
            *_top_rows(state["files"]),
            "",
            "## Pola Jam Aktivitas",
            f"- Pagi (05–11): {int(tb.get('pagi') or 0)} aksi",
            f"- Siang (12–16): {int(tb.get('siang') or 0)} aksi",
            f"- Sore (17–19): {int(tb.get('sore') or 0)} aksi",
            f"- Malam (20–04): {int(tb.get('malam') or 0)} aksi",
            "",
            "## Rapor Keberhasilan Tool",
            *tool_lines,
            "",
        ]
        atomic_write_text(self._vault_dir / "profile" / "HABITS.md", "\n".join(lines))

    def _write_auto_lessons(self, state: dict[str, Any]) -> None:
        avoid = sorted(
            [p for p in state["patterns"].values() if int(p.get("fail_count") or 0) >= 2],
            key=lambda p: (int(p.get("consecutive_fails") or 0), int(p.get("fail_count") or 0)),
            reverse=True,
        )[:20]
        recovered = sorted(
            [p for p in state["patterns"].values() if int(p.get("recovered_count") or 0) >= 1],
            key=lambda p: float(p.get("last_ts") or 0),
            reverse=True,
        )[:15]
        lines = [
            "---",
            f"updated: {_fmt_ts()}",
            "type: lessons",
            "tags: [xiaozhi, lessons, avoid]",
            "---",
            "",
            "# Pelajaran Otomatis (Berhasil vs Jangan Diulang)",
            "",
            "## Jangan Diulang (Gagal Berulang)",
        ]
        if avoid:
            for p in avoid:
                err_txt = f" — `{p.get('last_error', '')}`" if p.get("last_error") else ""
                lines.append(
                    f"- **{p.get('pattern', '')}** (gagal {p.get('fail_count', 0)}x, berturut-turut {p.get('consecutive_fails', 0)}x, terakhir `{p.get('last_used_at', '')}`){err_txt}"
                )
        else:
            lines.append("- _(belum ada pola gagal berulang)_")
        lines.append("")
        lines.append("## Sempat Gagal lalu Berhasil (Pulih)")
        if recovered:
            for p in recovered:
                lines.append(
                    f"- **{p.get('pattern', '')}** (pulih {p.get('recovered_count', 0)}x, sukses {p.get('success_count', 0)}x, terakhir `{p.get('last_used_at', '')}`)"
                )
        else:
            lines.append("- _(belum ada catatan pemulihan)_")
        lines.append("")
        atomic_write_text(self._vault_dir / "lessons" / "AUTO_LESSONS.md", "\n".join(lines))

    def _list_recent_notes(self, limit: int = 8) -> list[dict[str, Any]]:
        notes: list[dict[str, Any]] = []
        for folder in ("sessions", "notes", "lessons"):
            d = self._vault_dir / folder
            if not d.is_dir():
                continue
            for md in d.glob("*.md"):
                if md.name == "AUTO_LESSONS.md":
                    continue
                try:
                    stat = md.stat()
                    rel = f"{folder}/{md.name}"
                    text = md.read_text(encoding="utf-8", errors="replace")
                    meta, body = _parse_frontmatter(text)
                    notes.append(
                        {
                            "path": rel,
                            "folder": folder,
                            "title": meta.get("title") or md.stem,
                            "updated": meta.get("updated") or datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                            "tags": meta.get("tags") or "",
                            "next_steps": meta.get("next_steps") or "",
                            "snippet": re.sub(r"\s+", " ", body).strip()[:200],
                            "mtime": stat.st_mtime,
                        }
                    )
                except Exception:
                    continue
        notes.sort(key=lambda n: n["mtime"], reverse=True)
        for n in notes:
            n.pop("mtime", None)
        return notes[:limit]

    def _write_index(self, state: dict[str, Any]) -> None:
        recent_actions = list(reversed(state.get("recent_actions") or []))[:5]
        recent_sites = sorted(
            (state.get("websites") or {}).values(),
            key=lambda x: float(x.get("last_ts") or 0),
            reverse=True,
        )[:5]
        recent_notes = self._list_recent_notes(limit=5)
        avoid = [
            p for p in (state.get("patterns") or {}).values()
            if int(p.get("consecutive_fails") or 0) >= 2
        ][:5]

        today = _fmt_date()
        lines = [
            "---",
            f"updated: {_fmt_ts()}",
            "type: index",
            "tags: [xiaozhi, index]",
            "---",
            "",
            "# Indeks Memori Xiaozhi",
            "",
            f"- Log hari ini: [[daily/{today}]]",
            "- Daftar file buatan: [[files/recent]]",
            "- Profil kebiasaan: [[profile/HABITS]]",
            "- Riwayat browser: [[browser/recent]]",
            "- Pelajaran otomatis: [[lessons/AUTO_LESSONS]]",
            f"- Folder Output: `{self._output_dir}`",
            "",
            "## Aksi Terakhir",
        ]
        if recent_actions:
            for a in recent_actions:
                lines.append(
                    f"- `{a['ts']}` [{a['status'].upper()}] `{a['tool']}` — {a.get('summary', '')}"
                )
        else:
            lines.append("- _(belum ada aktivitas)_")

        lines.append("")
        lines.append("## Catatan & Sesi Terbaru")
        if recent_notes:
            for n in recent_notes:
                link = f"[[{n['path'][:-3]}|{n['title']}]]"
                nxt = f" | Lanjut: {n['next_steps']}" if n.get("next_steps") else ""
                lines.append(f"- {link} (`{n['updated']}`){nxt}")
        else:
            lines.append("- _(belum ada catatan)_")

        lines.append("")
        lines.append("## Website Terakhir")
        if recent_sites:
            for s in recent_sites:
                lines.append(f"- **{s.get('label', '')}** ({s.get('count', 0)}x) — `{s.get('last_used_at', '')}`")
        else:
            lines.append("- _(belum ada riwayat website)_")

        if avoid:
            lines.append("")
            lines.append("## Peringatan: Jangan Diulang")
            for p in avoid:
                lines.append(
                    f"- **{p.get('pattern', '')}** (gagal {p.get('consecutive_fails', 0)}x berturut-turut)"
                )

        lines.append("")
        atomic_write_text(self._vault_dir / "_INDEX.md", "\n".join(lines))

    async def save_note(
        self,
        title: str,
        content: str,
        *,
        folder: str = "notes",
        tags: str = "",
        next_steps: str = "",
        append: bool = False,
    ) -> dict[str, Any]:
        clean_title = redact_secrets(title).strip()
        if not clean_title:
            raise ValueError("Judul catatan tidak boleh kosong.")
        safe_body = redact_secrets(content).strip()
        safe_next = redact_secrets(next_steps).strip()
        clean_folder = (folder or "notes").strip().lower()
        if clean_folder not in _ALLOWED_FOLDERS:
            raise ValueError(f"Folder harus salah satu dari: {', '.join(sorted(_ALLOWED_FOLDERS))}.")
        tag_list = _normalize_tags(tags)
        if clean_folder not in tag_list:
            tag_list.insert(0, clean_folder)
        if "xiaozhi" not in tag_list:
            tag_list.insert(0, "xiaozhi")

        def _write() -> dict[str, Any]:
            now_dt = _now_local()
            ts = _fmt_ts(now_dt)
            date_prefix = _fmt_date(now_dt)
            slug = _slugify(clean_title)
            filename = f"{date_prefix}-{slug}.md" if clean_folder == "sessions" else f"{slug}.md"
            path = self._resolve_vault_path(f"{clean_folder}/{filename}")
            rel = f"{clean_folder}/{filename}"

            with self._lock:
                created = ts
                final_body = safe_body
                if append and path.is_file():
                    old_text = path.read_text(encoding="utf-8", errors="replace")
                    old_meta, old_body = _parse_frontmatter(old_text)
                    created = old_meta.get("created") or ts
                    if not safe_next and old_meta.get("next_steps"):
                        non_empty_next = old_meta["next_steps"]
                    else:
                        non_empty_next = safe_next
                    final_body = f"{old_body.strip()}\n\n### Update {ts}\n{safe_body}".strip()
                else:
                    non_empty_next = safe_next

                fm = [
                    "---",
                    f"title: {_safe_yaml_str(clean_title)}",
                    f"created: {created}",
                    f"updated: {ts}",
                    f"folder: {clean_folder}",
                    f"tags: [{', '.join(tag_list)}]",
                ]
                if non_empty_next:
                    fm.append(f"next_steps: {_safe_yaml_str(non_empty_next)}")
                fm.extend(["---", "", f"# {clean_title}", "", final_body])
                if non_empty_next:
                    fm.extend(["", "## Langkah Lanjut", f"- {non_empty_next}"])
                fm.append("")
                atomic_write_text(path, "\n".join(fm))

                self._append_daily(
                    f"- `{_fmt_time(now_dt)}` [CATATAN] [[{rel[:-3]}|{clean_title}]]"
                    + (f" — lanjut: {non_empty_next[:100]}" if non_empty_next else ""),
                    dt=now_dt,
                )
                self._write_index(self._load_state())
                return {
                    "status": "success",
                    "path": rel,
                    "title": clean_title,
                    "updated": ts,
                    "tags": tag_list,
                    "next_steps": non_empty_next,
                    "obsidian_link": f"[[{rel[:-3]}|{clean_title}]]",
                }

        return await asyncio.to_thread(_write)

    async def read_note(
        self,
        path: str,
        *,
        offset: int = 0,
        max_chars: int = 4000,
    ) -> dict[str, Any]:
        def _read() -> dict[str, Any]:
            target = self._resolve_vault_path(path)
            if not target.is_file():
                return {"status": "error", "message": f"Catatan tidak ditemukan: {path}"}
            text = target.read_text(encoding="utf-8", errors="replace")
            total = len(text)
            safe_off = max(0, int(offset or 0))
            safe_max = max(200, min(int(max_chars or 4000), _MAX_READ_CHARS))
            chunk = text[safe_off : safe_off + safe_max]
            end = safe_off + len(chunk)
            has_more = end < total
            rel = str(target.relative_to(self._vault_dir.resolve())).replace("\\", "/")
            return {
                "status": "success",
                "path": rel,
                "content": chunk,
                "offset": safe_off,
                "total_chars": total,
                "has_more": has_more,
                "next_offset": end if has_more else None,
            }

        return await asyncio.to_thread(_read)

    async def delete_note(self, path: str) -> dict[str, Any]:
        def _delete() -> dict[str, Any]:
            target = self._resolve_vault_path(path)
            rel = str(target.relative_to(self._vault_dir.resolve())).replace("\\", "/")
            if not target.is_file():
                return {"status": "error", "message": f"Catatan tidak ditemukan: {rel}"}
            if rel in ("_INDEX.md",):
                return {"status": "error", "message": "File _INDEX.md adalah indeks otomatis dan tidak bisa dihapus."}
            with self._lock:
                target.unlink()
                self._write_index(self._load_state())
            return {"status": "success", "deleted": rel}

        return await asyncio.to_thread(_delete)

    async def search(
        self,
        query: str,
        *,
        folder: str = "",
        limit: int = 10,
    ) -> dict[str, Any]:
        q = (query or "").strip().lower()
        if not q:
            raise ValueError("Kata kunci pencarian tidak boleh kosong.")
        lim = max(1, min(int(limit or 10), 30))
        folder_filter = (folder or "").strip().lower().strip("/")

        def _search() -> dict[str, Any]:
            hits: list[dict[str, Any]] = []
            vault_root = self._vault_dir.resolve()
            search_root = (vault_root / folder_filter).resolve() if folder_filter else vault_root
            try:
                search_root.relative_to(vault_root)
            except ValueError:
                return {"status": "error", "message": "Folder pencarian tidak valid."}

            if search_root.is_dir():
                for md in search_root.rglob("*.md"):
                    if "/.state/" in str(md).replace("\\", "/"):
                        continue
                    rel = str(md.relative_to(vault_root)).replace("\\", "/")
                    try:
                        text = md.read_text(encoding="utf-8", errors="replace")
                    except Exception:
                        continue
                    meta, body = _parse_frontmatter(text)
                    hay = f"{rel} {meta.get('title', '')} {meta.get('tags', '')} {meta.get('next_steps', '')} {body}".lower()
                    if q not in hay:
                        continue
                    pos = body.lower().find(q)
                    if pos >= 0:
                        start = max(0, pos - 60)
                        snippet = re.sub(r"\s+", " ", body[start : start + 180]).strip()
                    else:
                        snippet = re.sub(r"\s+", " ", body[:160]).strip()
                    score = 2 if q in (meta.get("title") or rel).lower() else 1
                    hits.append(
                        {
                            "source": "vault",
                            "path": rel,
                            "title": meta.get("title") or md.stem,
                            "updated": meta.get("updated") or meta.get("date") or "",
                            "tags": meta.get("tags") or "",
                            "snippet": snippet,
                            "_score": score,
                        }
                    )

            hits.sort(key=lambda h: (h["_score"], h.get("updated", "")), reverse=True)
            for h in hits:
                h.pop("_score", None)

            # Fallback/supplement from recent JSONL tool call audit log
            log_hits: list[dict[str, Any]] = []
            log_file = self._log_dir / "tool_calls.jsonl"
            if log_file.is_file():
                try:
                    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]
                    for raw in reversed(lines):
                        if q not in raw.lower():
                            continue
                        try:
                            entry = json.loads(raw)
                        except Exception:
                            continue
                        log_hits.append(entry)
                        if len(log_hits) >= 8:
                            break
                except Exception:
                    pass

            output_hits = [
                f
                for f in scan_output_files(self._output_dir, limit=120)
                if q in f["name"].lower() or q in f["rel_path"].lower() or q in f["category"].lower()
            ][:10]

            return {
                "status": "success",
                "query": query,
                "notes": hits[:lim],
                "output_files": output_hits,
                "tool_log_hits": log_hits,
            }

        return await asyncio.to_thread(_search)

    async def get_recent(
        self,
        *,
        days: int = 2,
        max_chars: int = 4500,
    ) -> dict[str, Any]:
        """One-call Hermione briefing: time, recent actions, notes, habits, skills, and failures to avoid."""
        safe_days = max(1, min(int(days or 2), 14))
        safe_max = max(800, min(int(max_chars or 4500), 12000))

        def _brief() -> dict[str, Any]:
            now_dt = _now_local()
            state = self._load_state()
            recent_actions = list(reversed(state.get("recent_actions") or []))[:8]
            recent_notes = self._list_recent_notes(limit=6)

            def _top(table: dict[str, dict[str, Any]], key: str = "count", n: int = 5) -> list[dict[str, Any]]:
                rows = sorted(
                    table.values(),
                    key=lambda x: (int(x.get(key) or 0), float(x.get("last_ts") or 0)),
                    reverse=True,
                )[:n]
                return [
                    {
                        "label": r.get("label", ""),
                        "target": r.get("target", ""),
                        "count": int(r.get("count") or 0),
                        "success_count": int(r.get("success_count") or 0),
                        "fail_count": int(r.get("fail_count") or 0),
                        "last_used_at": r.get("last_used_at", ""),
                    }
                    for r in rows
                ]

            avoid = sorted(
                [p for p in (state.get("patterns") or {}).values() if int(p.get("fail_count") or 0) >= 2],
                key=lambda p: (int(p.get("consecutive_fails") or 0), int(p.get("fail_count") or 0)),
                reverse=True,
            )[:6]

            daily_lines: list[str] = []
            for d in range(safe_days):
                day_str = _fmt_date(now_dt - timedelta(days=d))
                p = self._vault_dir / "daily" / f"{day_str}.md"
                if p.is_file():
                    entries = [
                        ln for ln in p.read_text(encoding="utf-8", errors="replace").splitlines()
                        if ln.startswith("- ")
                    ]
                    if entries:
                        daily_lines.append(f"[{day_str}]")
                        daily_lines.extend(entries[-10:])

            top_skills: list[dict[str, Any]] = []
            ego_recent_history: list[dict[str, Any]] = []
            if self._skill_memory is not None:
                if hasattr(self._skill_memory, "get_top_skills_summary_sync"):
                    try:
                        top_skills = self._skill_memory.get_top_skills_summary_sync(limit=5)
                    except Exception:
                        pass
                if hasattr(self._skill_memory, "get_recent_ego_history_sync"):
                    try:
                        ego_recent_history = self._skill_memory.get_recent_ego_history_sync(limit=5)
                    except Exception:
                        pass

            unfinished: list[dict[str, Any]] = []
            last_topic = ""
            if self._agent_orchestrator is not None and hasattr(self._agent_orchestrator, "get_unfinished_summary"):
                try:
                    agent_sum = self._agent_orchestrator.get_unfinished_summary()
                    unfinished = list(agent_sum.get("unfinished_tasks") or [])[:5]
                    last_topic = str(agent_sum.get("last_topic") or "")
                except Exception:
                    pass

            # Read recent automation runs (today / yesterday / last N days) from shared SQLite DB
            automation_pending: list[dict[str, Any]] = []
            automation_recent: list[dict[str, Any]] = []
            try:
                import sqlite3

                db_path = self._vault_dir.parent / "Data" / "xiaodesk.db"
                if db_path.is_file():
                    cutoff_str = _fmt_ts(now_dt - timedelta(days=safe_days))
                    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=3.0)
                    conn.row_factory = sqlite3.Row
                    try:
                        rows = conn.execute(
                            "SELECT r.run_id, r.wf_id, w.name AS workflow_name, r.status, COALESCE(r.phase, '') AS phase, r.attempt_count, "
                            "r.current_nd_id, r.current_node_label, r.completed_nodes, r.total_nodes, r.error, r.fix_hint, r.updated_at, r.started_at "
                            "FROM workflow_runs r LEFT JOIN workflows w ON w.wf_id = r.wf_id "
                            "WHERE COALESCE(NULLIF(r.updated_at,''), r.started_at) >= ? "
                            "ORDER BY COALESCE(NULLIF(r.updated_at,''), r.started_at) DESC LIMIT 12",
                            (cutoff_str,),
                        ).fetchall()
                        for r in rows:
                            item = dict(r)
                            automation_recent.append(item)
                            if item["status"] in ("paused", "error", "cancelled"):
                                automation_pending.append(item)
                    finally:
                        conn.close()
            except Exception:
                pass

            suggested_followup = ""
            if automation_pending:
                top_p = automation_pending[0]
                wf_lbl = top_p.get("workflow_name") or top_p.get("wf_id")
                suggested_followup = (
                    f"Ada sesi automation terakhir yang belum selesai: '{wf_lbl}' ({top_p['run_id']}, "
                    f"status='{top_p['status']}', phase='{top_p.get('phase') or '-'}', progres {top_p.get('completed_nodes', 0)}/{top_p.get('total_nodes', 0)} node, "
                    f"berhenti di {top_p.get('current_node_label') or 'node tertunda'}). "
                    f"WAJIB konfirmasi ke user: 'Apakah kamu yakin ingin melanjutkan sesi terakhir \"{wf_lbl}\" di {top_p.get('current_node_label') or 'node ini'}, "
                    "melompat ke node tertentu, atau mengulang dari awal?' Lalu panggil automation.resume(run_id=...) jika user setuju."
                )

            payload: dict[str, Any] = {
                "status": "success",
                "now": _fmt_ts(now_dt),
                "weekday": now_dt.strftime("%A"),
                "time_bucket": _day_bucket(now_dt),
                "vault_path": str(self._vault_dir),
                "output_dir": str(self._output_dir),
                "recent_output_files": scan_output_files(self._output_dir, limit=10),
                "last_topic": last_topic,
                "unfinished_tasks": unfinished,
                "pending_automations": automation_pending[:6],
                "automation_runs_recent": automation_recent[:8],
                "suggested_followup": suggested_followup,
                "last_actions": recent_actions,
                "recent_notes": recent_notes,
                "recent_websites": _top(state["websites"], key="last_ts", n=5),
                "ego_recent_history": ego_recent_history,
                "top_websites": _top(state["websites"], key="count", n=5),
                "top_apps": _top(state["apps"], key="count", n=5),
                "top_files": _top(state["files"], key="count", n=5),
                "top_skills": top_skills,
                "avoid_patterns": [
                    {
                        "pattern": p.get("pattern", ""),
                        "fail_count": int(p.get("fail_count") or 0),
                        "consecutive_fails": int(p.get("consecutive_fails") or 0),
                        "last_error": p.get("last_error", ""),
                        "last_used_at": p.get("last_used_at", ""),
                    }
                    for p in avoid
                ],
                "daily_tail": "\n".join(daily_lines)[-1200:],
            }
            # Keep briefing compact if caller requests a smaller token budget.
            encoded = json.dumps(payload, ensure_ascii=False)
            if len(encoded) > safe_max:
                payload["daily_tail"] = payload["daily_tail"][-400:]
                payload["recent_notes"] = payload["recent_notes"][:4]
                payload["last_actions"] = payload["last_actions"][:5]
                payload["ego_recent_history"] = payload["ego_recent_history"][:3]
            return payload

        return await asyncio.to_thread(_brief)


def _unwrap_result_payload(parsed_result: Any) -> dict[str, Any]:
    if not isinstance(parsed_result, dict):
        return {}
    content = parsed_result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                raw = str(item.get("text") or "").strip()
                if raw.startswith("{"):
                    try:
                        inner = json.loads(raw)
                        if isinstance(inner, dict):
                            return inner
                    except Exception:
                        pass
    return parsed_result


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    raw = text or ""
    if not raw.startswith("---\n"):
        return {}, raw
    end_idx = raw.find("\n---", 4)
    if end_idx < 0:
        return {}, raw
    fm_block = raw[4:end_idx]
    body = raw[end_idx + 4 :].lstrip("\n")
    meta: dict[str, str] = {}
    for line in fm_block.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        val = v.strip()
        if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
            try:
                val = json.loads(val)
            except Exception:
                val = val[1:-1]
        meta[k.strip()] = val
    return meta, body
