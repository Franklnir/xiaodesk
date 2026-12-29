"""Self-learning skills, success memory, and Ego Lite history/bookmarks fuzzy lookup."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.logging import get_logger
from src.utils.common_utils import atomic_write_bytes
from src.utils.resource_finder import get_user_data_dir

logger = get_logger()

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_SKIP_HOST_HINTS = ("accounts.google.", "sso.", "auth.", "oauth")
_MAX_MEMORY_ENTRIES = 300


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _normalize_url_key(url: str) -> str:
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "/").rstrip("/") or "/"
    return f"{host}{path}"


def _host_stem(url: str) -> str:
    host = (urlparse((url or "").strip()).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host.split(".")[0] if host else ""


def _fmt_local_ts(epoch: float | None = None) -> str:
    from datetime import datetime, timezone

    if epoch is None:
        return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _reliability_delta(success_count: int, fail_count: int) -> float:
    total = success_count + fail_count
    if total <= 0:
        return 0.0
    rate = success_count / total
    if total >= 2 and rate < 0.5:
        return -round(0.18 * (1.0 - rate), 4)
    if rate >= 0.75:
        return round(min(0.08, 0.03 * math.log1p(success_count)), 4)
    return 0.0


def _merge_failed_approaches(existing: Any, new_item: str, *, limit: int = 8) -> list[str]:
    items = [str(x).strip() for x in (existing if isinstance(existing, list) else []) if str(x).strip()]
    cleaned = (new_item or "").strip()
    if cleaned:
        for part in cleaned.split("\n"):
            p = part.strip()
            if p and p not in items:
                items.append(p[:200])
    return items[-limit:]


def _skill_metrics_fields(prev: dict[str, Any], *, outcome: str = "", error_note: str = "", failed_approach: str = "") -> dict[str, Any]:
    now = time.time()
    succ = int(prev.get("success_count") or 0)
    fail = int(prev.get("fail_count") or 0)
    norm_out = (outcome or "").strip().lower()
    if norm_out in ("success", "ok", "berhasil", "pass"):
        succ += 1
    elif norm_out in ("fail", "failed", "error", "gagal"):
        fail += 1
    total = succ + fail
    rate = round((succ / total) * 100.0, 1) if total > 0 else 100.0
    last_err = str(prev.get("last_error") or "")
    if error_note.strip():
        last_err = error_note.strip()[:220]
    failed_list = _merge_failed_approaches(prev.get("failed_approaches"), failed_approach)
    return {
        "success_count": succ,
        "fail_count": fail,
        "success_rate_pct": rate,
        "failed_approaches": failed_list,
        "last_error": last_err,
        "last_used_at": _fmt_local_ts(now) if (norm_out or prev.get("last_used_at")) else prev.get("last_used_at", ""),
        "updated_at": now,
    }


def _skill_sort_key(skill: dict[str, Any]) -> tuple[float, int, float]:
    succ = int(skill.get("success_count") or 0)
    fail = int(skill.get("fail_count") or 0)
    total = succ + fail
    rate = (succ / total) if total > 0 else 0.7
    return (rate, int(skill.get("use_count") or 0) + succ, float(skill.get("updated_at") or 0))


def _fuzzy_score(
    query: str,
    *,
    title: str = "",
    target: str = "",
    aliases: str = "",
    description: str = "",
    visit_count: int = 1,
    source_boost: float = 0.0,
) -> float:
    q = (query or "").strip().lower()
    if not q:
        return 0.0

    q_tokens = _tokenize(q)
    if not q_tokens:
        return 0.0

    host = (urlparse(target).hostname or "").lower()
    stem = _host_stem(target)
    fields = [
        ("stem", stem, 1.0),
        ("aliases", aliases.lower(), 0.98),
        ("title", title.lower(), 0.95),
        ("host", host, 0.90),
        ("target", target.lower(), 0.78),
        ("desc", description.lower(), 0.72),
    ]

    best = 0.0
    for _fname, text, weight in fields:
        if not text:
            continue
        if q == text:
            best = max(best, 1.0 * weight)
            continue
        words = _tokenize(text)
        if q in words:
            best = max(best, 0.97 * weight)
        elif q in text:
            best = max(best, 0.90 * weight)

        # Token-by-token fuzzy & prefix comparison (handles STT drift e.g. "simbar" -> "simba")
        for qt in q_tokens:
            if len(qt) < 2:
                continue
            for wt in words:
                if len(wt) < 2:
                    continue
                if qt == wt:
                    best = max(best, 0.96 * weight)
                elif wt.startswith(qt) or qt.startswith(wt):
                    ratio = min(len(qt), len(wt)) / max(len(qt), len(wt))
                    if ratio >= 0.65:
                        best = max(best, (0.78 + 0.17 * ratio) * weight)
                else:
                    sim = SequenceMatcher(None, qt, wt, autojunk=False).ratio()
                    if sim >= 0.72:
                        best = max(best, sim * weight)

        full_sim = SequenceMatcher(None, q, text[:120], autojunk=False).ratio()
        if full_sim >= 0.65:
            best = max(best, full_sim * weight * 0.9)

    if len(q_tokens) > 1:
        combined_words = set(_tokenize(f"{stem} {aliases} {title} {host}"))
        overlap = sum(1 for qt in q_tokens if qt in combined_words) / len(q_tokens)
        best = max(best, overlap * 0.93)

    if best <= 0.0:
        return 0.0

    # Popularity boost for frequently opened websites/skills, penalty for SSO hops
    freq_bonus = min(0.14, 0.028 * math.log1p(max(0, visit_count)))
    sso_penalty = -0.10 if any(h in host for h in _SKIP_HOST_HINTS) else 0.0
    return round(min(1.25, best + freq_bonus + source_boost + sso_penalty), 4)


def default_ego_user_data_dir() -> Path | None:
    if sys_appdata := os.environ.get("LOCALAPPDATA"):
        cand = Path(sys_appdata) / "Citro Labs" / "ego lite" / "User Data"
        if cand.is_dir():
            return cand
    for cand in (
        Path.home() / "AppData" / "Local" / "Citro Labs" / "ego lite" / "User Data",
        Path.home() / "Library" / "Application Support" / "Citro Labs" / "ego lite" / "User Data",
    ):
        if cand.is_dir():
            return cand
    return None


def _collect_bookmark_nodes(node: Any, out: list[dict[str, Any]]) -> None:
    if not isinstance(node, dict):
        return
    if node.get("type") == "url" and node.get("url"):
        out.append(
            {
                "url": str(node["url"]),
                "title": str(node.get("name") or ""),
                "visit_count": 20,
                "source": "ego_bookmark",
            }
        )
    for child in node.get("children") or []:
        _collect_bookmark_nodes(child, out)


_CHROME_EPOCH_OFFSET_SEC = 11644473600


def _chrome_time_to_epoch(raw_ts: Any) -> float:
    """Convert Chromium WebKit microseconds-since-1601 timestamp to Unix epoch seconds."""
    try:
        val = int(raw_ts or 0)
    except (TypeError, ValueError):
        return 0.0
    if val <= 0:
        return 0.0
    sec = (val / 1_000_000.0) - _CHROME_EPOCH_OFFSET_SEC
    return sec if sec > 0 else 0.0


def _read_profile_email_map(user_data_dir: Path | None) -> dict[str, dict[str, str]]:
    """Read non-secret profile display names and Google emails from Local State info_cache."""
    out: dict[str, dict[str, str]] = {}
    if user_data_dir is None:
        return out
    ls = user_data_dir / "Local State"
    if not ls.is_file():
        return out
    try:
        data = json.loads(ls.read_text(encoding="utf-8", errors="ignore"))
        ic = (data.get("profile") or {}).get("info_cache") or {}
        if isinstance(ic, dict):
            for pid, meta in ic.items():
                if not isinstance(meta, dict):
                    continue
                email = str(meta.get("user_name") or "").strip()
                name = str(meta.get("name") or pid).strip()
                out[str(pid)] = {"name": name, "email": email, "label": email or f"{name} ({pid})"}
    except Exception:
        pass
    return out


def _default_chrome_user_data_dir() -> Path | None:
    import sys

    if sys.platform == "win32":
        p = Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "User Data"
        return p if p.is_dir() else None
    if sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
        return p if p.is_dir() else None
    return None


def _read_ego_browser_entries(user_data_dir: Path | None) -> list[dict[str, Any]]:
    if user_data_dir is None or not user_data_dir.is_dir():
        return []
    entries: list[dict[str, Any]] = []

    profile_dirs = [p for p in sorted(user_data_dir.iterdir()) if p.is_dir()]
    for prof in profile_dirs:
        bm_file = prof / "Bookmarks"
        if bm_file.is_file():
            try:
                data = json.loads(bm_file.read_text(encoding="utf-8", errors="replace"))
                for root_val in (data.get("roots") or {}).values():
                    _collect_bookmark_nodes(root_val, entries)
            except Exception as exc:
                logger.debug("Read Ego Bookmarks failed (%s): %s", prof.name, exc)

        hist_file = prof / "History"
        if hist_file.is_file():
            tmp = Path(tempfile.gettempdir()) / f"xz_ego_hist_{uuid.uuid4().hex[:10]}.db"
            try:
                shutil.copy2(hist_file, tmp)
                con = sqlite3.connect(str(tmp))
                try:
                    rows = con.execute(
                        "SELECT url, title, visit_count, last_visit_time "
                        "FROM urls WHERE hidden = 0 AND visit_count > 0 "
                        "ORDER BY visit_count DESC, last_visit_time DESC LIMIT 1000"
                    ).fetchall()
                    recent_rows = con.execute(
                        "SELECT url, title, visit_count, last_visit_time "
                        "FROM urls WHERE hidden = 0 AND visit_count > 0 "
                        "ORDER BY last_visit_time DESC LIMIT 200"
                    ).fetchall()
                    seen_urls: set[str] = set()
                    for url, title, visits, last_raw in (*recent_rows, *rows):
                        u = str(url or "").strip()
                        if not u.startswith(("http://", "https://")) or u in seen_urls:
                            continue
                        seen_urls.add(u)
                        last_epoch = _chrome_time_to_epoch(last_raw)
                        entries.append(
                            {
                                "url": u,
                                "title": str(title or ""),
                                "visit_count": int(visits or 1),
                                "last_visit_ts": last_epoch,
                                "last_visit_at": _fmt_local_ts(last_epoch) if last_epoch else "",
                                "source": "ego_history",
                                "profile": prof.name,
                            }
                        )
                finally:
                    con.close()
            except Exception as exc:
                logger.debug("Read Ego History failed (%s): %s", prof.name, exc)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    return entries


class SkillMemoryService:
    """Stores learned skills/SOPs, records successful actions, and resolves fuzzy queries."""

    def __init__(
        self,
        *,
        store_path: Path | None = None,
        ego_user_data_dir: Path | None = None,
    ) -> None:
        self._store_path = (
            store_path
            if store_path is not None
            else (get_user_data_dir() / "xiaovox_skills.json")
        )
        self._ego_dir = ego_user_data_dir
        self._lock = threading.RLock()
        self._ego_cache: tuple[float, list[dict[str, Any]]] | None = None

    def _resolve_ego_dir(self) -> Path | None:
        return self._ego_dir if self._ego_dir is not None else default_ego_user_data_dir()

    def _load_store(self) -> dict[str, Any]:
        with self._lock:
            if not self._store_path.is_file():
                return {"skills": {}, "memory": []}
            try:
                data = json.loads(self._store_path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    return {"skills": {}, "memory": []}
                skills = data.get("skills")
                memory = data.get("memory")
                return {
                    "skills": dict(skills) if isinstance(skills, dict) else {},
                    "memory": list(memory) if isinstance(memory, list) else [],
                }
            except Exception as exc:
                logger.warning("Gagal membaca store skill/memory: %s", exc)
                return {"skills": {}, "memory": []}

    def _save_store(self, data: dict[str, Any]) -> None:
        with self._lock:
            self._store_path.parent.mkdir(parents=True, exist_ok=True)
            raw = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            atomic_write_bytes(self._store_path, raw, suffix=".tmp", replace=os.replace)

    def _get_ego_entries(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        if self._ego_cache is not None and (now - self._ego_cache[0]) <= 20.0:
            return self._ego_cache[1]
        entries = _read_ego_browser_entries(self._resolve_ego_dir())
        self._ego_cache = (now, entries)
        return entries

    def record_success_sync(
        self,
        *,
        kind: str,
        target: str,
        title: str = "",
        aliases: str = "",
        note: str = "",
    ) -> None:
        tgt = (target or "").strip()
        if not tgt:
            return
        now = time.time()
        norm_key = _normalize_url_key(tgt) if tgt.startswith(("http://", "https://")) else tgt.lower()
        with self._lock:
            data = self._load_store()
            memory: list[dict[str, Any]] = data["memory"]
            existing = next(
                (m for m in memory if m.get("key") == norm_key and m.get("kind") == kind),
                None,
            )
            if existing is not None:
                existing["target"] = tgt
                if title.strip():
                    existing["title"] = title.strip()
                if aliases.strip():
                    prev = {a.strip() for a in str(existing.get("aliases") or "").split(",") if a.strip()}
                    prev.update(a.strip() for a in aliases.split(",") if a.strip())
                    existing["aliases"] = ", ".join(sorted(prev))
                if note.strip():
                    existing["note"] = note.strip()
                existing["success_count"] = int(existing.get("success_count") or 0) + 1
                existing["last_used"] = now
            else:
                memory.append(
                    {
                        "key": norm_key,
                        "kind": kind,
                        "target": tgt,
                        "title": title.strip() or _host_stem(tgt) or tgt,
                        "aliases": aliases.strip(),
                        "note": note.strip(),
                        "success_count": 1,
                        "last_used": now,
                    }
                )
            if len(memory) > _MAX_MEMORY_ENTRIES:
                memory.sort(
                    key=lambda m: (int(m.get("success_count") or 0), float(m.get("last_used") or 0)),
                    reverse=True,
                )
                data["memory"] = memory[:_MAX_MEMORY_ENTRIES]
            self._save_store(data)

    async def save_skill(
        self,
        name: str,
        description: str,
        *,
        target_or_url: str = "",
        aliases: str = "",
        steps: str = "",
        tool_hint: str = "",
        failed_approaches: str = "",
        outcome: str = "",
        error_note: str = "",
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Nama skill tidak boleh kosong.")
        desc = (description or "").strip()
        if (
            not desc
            and not target_or_url.strip()
            and not steps.strip()
            and not failed_approaches.strip()
            and not outcome.strip()
        ):
            raise ValueError("Berikan deskripsi, URL/target, langkah, hasil, atau catatan gagal skill.")

        def _save() -> dict[str, Any]:
            with self._lock:
                data = self._load_store()
                key = clean_name.lower()
                prev = data["skills"].get(key) or {}
                metrics = _skill_metrics_fields(
                    prev,
                    outcome=outcome,
                    error_note=error_note,
                    failed_approach=failed_approaches,
                )
                entry = {
                    "name": clean_name,
                    "description": desc or prev.get("description", ""),
                    "target_or_url": target_or_url.strip() or prev.get("target_or_url", ""),
                    "aliases": aliases.strip() or prev.get("aliases", ""),
                    "steps": steps.strip() or prev.get("steps", ""),
                    "tool_hint": tool_hint.strip() or prev.get("tool_hint", ""),
                    "use_count": int(prev.get("use_count") or 0),
                    **metrics,
                }
                data["skills"][key] = entry
                self._save_store(data)
                return entry

        saved = await asyncio.to_thread(_save)
        return {
            "status": "success",
            "message": f"Skill '{saved['name']}' tersimpan (sukses {saved['success_count']}, gagal {saved['fail_count']}, rate {saved['success_rate_pct']}%).",
            "skill": saved,
        }

    def get_recent_ego_history_sync(self, *, limit: int = 5) -> list[dict[str, Any]]:
        """Return recent Ego Lite History metadata only (no cookies, localStorage, or HTTP cache)."""
        from src.mcp.tools.memory.service import redact_secrets

        max_rows = max(1, min(int(limit or 5), 15))
        raw_items = [
            e
            for e in self._get_ego_entries()
            if e.get("source") == "ego_history"
            and str(e.get("url") or "").startswith(("http://", "https://"))
            and not any(h in (urlparse(str(e.get("url") or "")).hostname or "").lower() for h in _SKIP_HOST_HINTS)
        ]
        raw_items.sort(
            key=lambda e: (float(e.get("last_visit_ts") or 0.0), int(e.get("visit_count") or 0)),
            reverse=True,
        )
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in raw_items:
            raw_url = str(entry.get("url") or "")
            key = _normalize_url_key(raw_url)
            if not key or key in seen:
                continue
            seen.add(key)
            # Strip query string to avoid surfacing tokens/session params in briefings.
            clean_url = redact_secrets(raw_url.split("?", 1)[0].split("#", 1)[0])[:180]
            out.append(
                {
                    "title": redact_secrets(str(entry.get("title") or key))[:100],
                    "url": clean_url,
                    "visit_count": int(entry.get("visit_count") or 1),
                    "last_visit_at": str(entry.get("last_visit_at") or ""),
                    "profile": str(entry.get("profile") or ""),
                }
            )
            if len(out) >= max_rows:
                break
        return out

    def get_top_skills_summary_sync(self, *, limit: int = 5) -> list[dict[str, Any]]:
        data = self._load_store()
        ranked = sorted(data["skills"].values(), key=_skill_sort_key, reverse=True)[:limit]
        return [
            {
                "name": s.get("name", ""),
                "target_or_url": s.get("target_or_url", ""),
                "use_count": int(s.get("use_count") or 0),
                "success_count": int(s.get("success_count") or 0),
                "fail_count": int(s.get("fail_count") or 0),
                "success_rate_pct": float(s.get("success_rate_pct") or 100.0),
                "failed_approaches": list(s.get("failed_approaches") or [])[:3],
                "last_used_at": s.get("last_used_at", ""),
            }
            for s in ranked
        ]

    async def get_skill(self, name: str) -> dict[str, Any]:
        key = (name or "").strip().lower()
        if not key:
            raise ValueError("Nama skill tidak boleh kosong.")

        def _read() -> dict[str, Any]:
            with self._lock:
                data = self._load_store()
                matched_key: str | None = None
                best_score = 0.0
                if key in data["skills"]:
                    matched_key = key
                    best_score = 1.0
                else:
                    for s_key, skill in data["skills"].items():
                        sc = _fuzzy_score(
                            key,
                            title=skill.get("name", ""),
                            target=skill.get("target_or_url", ""),
                            aliases=skill.get("aliases", ""),
                            description=skill.get("description", ""),
                            visit_count=int(skill.get("use_count") or 1),
                        )
                        sc += _reliability_delta(
                            int(skill.get("success_count") or 0),
                            int(skill.get("fail_count") or 0),
                        )
                        if sc > best_score:
                            best_score = sc
                            matched_key = s_key
                if matched_key is not None and best_score >= 0.60:
                    skill = data["skills"][matched_key]
                    skill["use_count"] = int(skill.get("use_count") or 0) + 1
                    skill["last_used_at"] = _fmt_local_ts()
                    self._save_store(data)
                    resp: dict[str, Any] = {"status": "success", "skill": skill}
                    if matched_key != key:
                        resp["matched_score"] = round(best_score, 4)
                    return resp
                return {"status": "error", "message": f"Skill '{name}' tidak ditemukan."}

        return await asyncio.to_thread(_read)

    async def delete_skill(self, name: str) -> dict[str, Any]:
        key = (name or "").strip().lower()
        if not key:
            raise ValueError("Nama skill tidak boleh kosong.")

        def _del() -> dict[str, Any]:
            with self._lock:
                data = self._load_store()
                removed = data["skills"].pop(key, None)
                if removed is None:
                    return {"status": "error", "message": f"Skill '{name}' tidak ditemukan."}
                self._save_store(data)
                return {"status": "success", "deleted": removed.get("name", name)}

        return await asyncio.to_thread(_del)

    async def list_skills(self, query: str = "", *, limit: int = 15) -> dict[str, Any]:
        q = (query or "").strip()
        if q:
            return await self.find_references(q, limit=limit)

        max_rows = max(1, min(int(limit or 15), 50))

        def _list() -> dict[str, Any]:
            data = self._load_store()
            skills = sorted(
                data["skills"].values(),
                key=_skill_sort_key,
                reverse=True,
            )[:max_rows]
            recent_memory = sorted(
                data["memory"],
                key=lambda m: (int(m.get("success_count") or 0), float(m.get("last_used") or 0)),
                reverse=True,
            )[:10]
            return {
                "status": "success",
                "skill_count": len(data["skills"]),
                "skills": skills,
                "learned_history_count": len(data["memory"]),
                "top_learned_history": recent_memory,
            }

        return await asyncio.to_thread(_list)

    def resolve_website_sync(self, query: str, *, limit: int = 5) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            return {"status": "error", "message": "Kata kunci website tidak boleh kosong."}

        data = self._load_store()
        candidates: list[dict[str, Any]] = []

        # 1. Explicit skills with URLs
        for skill in data["skills"].values():
            url = str(skill.get("target_or_url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            sc = _fuzzy_score(
                q,
                title=skill.get("name", ""),
                target=url,
                aliases=skill.get("aliases", ""),
                description=skill.get("description", ""),
                visit_count=max(5, int(skill.get("use_count") or 1)),
                source_boost=0.06,
            )
            sc += _reliability_delta(
                int(skill.get("success_count") or 0),
                int(skill.get("fail_count") or 0),
            )
            if sc >= 0.55:
                candidates.append(
                    {
                        "url": url,
                        "title": skill.get("name", ""),
                        "source": "skill",
                        "score": round(sc, 4),
                        "visit_count": int(skill.get("use_count") or 1),
                    }
                )

        # 2. Learned success memory
        for mem in data["memory"]:
            if mem.get("kind") != "website":
                continue
            url = str(mem.get("target") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            sc = _fuzzy_score(
                q,
                title=mem.get("title", ""),
                target=url,
                aliases=mem.get("aliases", ""),
                description=mem.get("note", ""),
                visit_count=int(mem.get("success_count") or 1),
                source_boost=0.04,
            )
            if sc >= 0.55:
                candidates.append(
                    {
                        "url": url,
                        "title": mem.get("title", ""),
                        "source": "learned_memory",
                        "score": sc,
                        "visit_count": int(mem.get("success_count") or 1),
                    }
                )

        # 3. Real Ego Lite history & bookmarks (enriched with profile_id / email when available)
        ego_prof_map = _read_profile_email_map(self._resolve_ego_dir())
        for entry in self._get_ego_entries():
            url = entry["url"]
            prof_id = str(entry.get("profile") or "")
            prof_meta = ego_prof_map.get(prof_id) or {}
            sc = _fuzzy_score(
                q,
                title=entry.get("title", ""),
                target=url,
                visit_count=int(entry.get("visit_count") or 1),
            )
            if sc >= 0.58:
                candidates.append(
                    {
                        "url": url,
                        "title": entry.get("title", ""),
                        "source": entry.get("source", "ego_history"),
                        "score": sc,
                        "visit_count": int(entry.get("visit_count") or 1),
                        "profile_id": prof_id,
                        "profile_email": prof_meta.get("email", ""),
                        "profile_label": prof_meta.get("label", prof_id),
                    }
                )

        # Deduplicate by normalized URL / host, keeping highest score
        deduped: dict[str, dict[str, Any]] = {}
        for item in candidates:
            key = _normalize_url_key(item["url"])
            prev = deduped.get(key)
            if prev is None or item["score"] > prev["score"]:
                deduped[key] = item

        ranked = sorted(
            deduped.values(),
            key=lambda c: (c["score"], c["visit_count"]),
            reverse=True,
        )[: max(1, min(limit, 15))]

        best = ranked[0] if ranked else None
        return {
            "status": "success" if best else "not_found",
            "query": q,
            "best": best,
            "matches": ranked,
        }

    def get_site_account_insights_sync(
        self,
        query: str = "",
        *,
        include_chrome: bool = True,
        limit: int = 15,
    ) -> dict[str, Any]:
        """Aggregate browser History metadata (domain + visit count + profile/Google email ONLY — NO cookies/passwords/tokens)."""
        q = str(query or "").strip().lower()
        cap = max(1, min(int(limit or 15), 40))
        sources: list[tuple[str, Path | None]] = [("ego", self._resolve_ego_dir())]
        if include_chrome:
            ch = _default_chrome_user_data_dir()
            if ch is not None:
                sources.append(("chrome", ch))

        # domain -> {total_visits, last_visit_ts, last_visit_at, sample_title, sample_url, profiles: key -> {...}}
        by_domain: dict[str, dict[str, Any]] = {}
        for browser_name, ud in sources:
            if ud is None or not ud.is_dir():
                continue
            prof_map = _read_profile_email_map(ud)
            for prof in sorted(ud.iterdir()):
                if not prof.is_dir():
                    continue
                hist_file = prof / "History"
                if not hist_file.is_file():
                    continue
                tmp = Path(tempfile.gettempdir()) / f"xz_hist_ins_{uuid.uuid4().hex[:10]}.db"
                try:
                    shutil.copy2(hist_file, tmp)
                    con = sqlite3.connect(str(tmp))
                    try:
                        rows = con.execute(
                            "SELECT url, title, visit_count, last_visit_time "
                            "FROM urls WHERE hidden = 0 AND visit_count > 0 "
                            "ORDER BY visit_count DESC LIMIT 500"
                        ).fetchall()
                    finally:
                        con.close()
                except Exception:
                    continue
                finally:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass

                meta = prof_map.get(prof.name) or {"name": prof.name, "email": "", "label": prof.name}
                p_key = f"{browser_name}:{prof.name}"
                for url, title, visits, last_raw in rows:
                    u = str(url or "").strip()
                    if not u.startswith(("http://", "https://")):
                        continue
                    parsed = urlparse(u)
                    domain = (parsed.netloc or "").lower().removeprefix("www.")
                    if not domain or domain in ("accounts.google.com", "localhost", "127.0.0.1"):
                        continue
                    clean_title = str(title or "").strip()
                    if q and q not in domain and q not in clean_title.lower():
                        continue
                    # Strip query string so OAuth/session tokens in URLs are NEVER exposed!
                    safe_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path[:80]}"
                    v_cnt = max(1, int(visits or 1))
                    ts_epoch = _chrome_time_to_epoch(last_raw)
                    rec = by_domain.get(domain)
                    if rec is None:
                        rec = {
                            "domain": domain,
                            "total_visits": 0,
                            "last_visit_ts": 0.0,
                            "last_visit_at": "",
                            "title": clean_title[:90],
                            "sample_url": safe_url,
                            "profiles": {},
                        }
                        by_domain[domain] = rec
                    rec["total_visits"] += v_cnt
                    if ts_epoch > rec["last_visit_ts"]:
                        rec["last_visit_ts"] = ts_epoch
                        rec["last_visit_at"] = _fmt_local_ts(ts_epoch)
                        if clean_title:
                            rec["title"] = clean_title[:90]
                    prec = rec["profiles"].get(p_key)
                    if prec is None:
                        prec = {
                            "browser": browser_name,
                            "profile_id": prof.name,
                            "profile_name": meta["name"],
                            "email": meta["email"],
                            "label": meta["label"],
                            "visits": 0,
                            "last_visit_ts": 0.0,
                            "last_visit_at": "",
                        }
                        rec["profiles"][p_key] = prec
                    prec["visits"] += v_cnt
                    if ts_epoch > prec["last_visit_ts"]:
                        prec["last_visit_ts"] = ts_epoch
                        prec["last_visit_at"] = _fmt_local_ts(ts_epoch)

        sites: list[dict[str, Any]] = []
        for rec in by_domain.values():
            plist = sorted(
                rec["profiles"].values(),
                key=lambda x: (x["browser"] != "ego", -x["visits"], -x["last_visit_ts"]),
            )
            best_all = max(plist, key=lambda x: (x["visits"], x["last_visit_ts"])) if plist else None
            best_ego = next((x for x in plist if x["browser"] == "ego"), None)
            sites.append({
                "domain": rec["domain"],
                "title": rec["title"],
                "sample_url": rec["sample_url"],
                "total_visits": rec["total_visits"],
                "last_visit_at": rec["last_visit_at"],
                "recommended_ego_profile": best_ego["profile_id"] if best_ego else "",
                "recommended_email": (best_all["email"] if best_all and best_all["email"] else (best_ego["email"] if best_ego else "")),
                "recommended_account": best_all["label"] if best_all else "",
                "profiles": [
                    {
                        "browser": p["browser"],
                        "profile_id": p["profile_id"],
                        "email": p["email"],
                        "label": p["label"],
                        "visits": p["visits"],
                        "last_visit_at": p["last_visit_at"],
                    }
                    for p in plist[:6]
                ],
            })
        sites.sort(key=lambda s: (-s["total_visits"], s["domain"]))
        return {
            "status": "success",
            "query": q,
            "count": min(len(sites), cap),
            "sites": sites[:cap],
            "privacy_note": "Hanya metadata History (domain, jumlah kunjungan, & email profil Local State). Tanpa cookie, password, atau query token URL.",
        }

    async def find_references(self, query: str, *, limit: int = 8) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise ValueError("Kata kunci pencarian tidak boleh kosong.")
        max_rows = max(1, min(int(limit or 8), 25))

        def _search() -> dict[str, Any]:
            data = self._load_store()
            skill_hits: list[dict[str, Any]] = []
            for skill in data["skills"].values():
                sc = _fuzzy_score(
                    q,
                    title=skill.get("name", ""),
                    target=skill.get("target_or_url", ""),
                    aliases=skill.get("aliases", ""),
                    description=skill.get("description", ""),
                    visit_count=max(2, int(skill.get("use_count") or 1)),
                    source_boost=0.05,
                )
                sc += _reliability_delta(
                    int(skill.get("success_count") or 0),
                    int(skill.get("fail_count") or 0),
                )
                if sc >= 0.50:
                    skill_hits.append({**skill, "score": round(sc, 4)})
            skill_hits.sort(key=lambda x: x["score"], reverse=True)

            web_res = self.resolve_website_sync(q, limit=max_rows)
            return {
                "status": "success",
                "query": q,
                "skills": skill_hits[:max_rows],
                "websites": web_res.get("matches", []),
                "best_website": web_res.get("best"),
            }

        return await asyncio.to_thread(_search)
