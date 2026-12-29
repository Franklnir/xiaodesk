"""Local relational SQLite database (with FTS5 file search & end-to-end ID tracing)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.desktop_app.security import (
    clamp_prompt,
    decrypt_secret,
    encrypt_secret,
    new_id,
    safe_log_text,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    is_secret INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS request_logs (
    req_id TEXT PRIMARY KEY,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL DEFAULT 1,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_req_created ON request_logs(created_at DESC);

CREATE TABLE IF NOT EXISTS tool_logs (
    log_id TEXT PRIMARY KEY,
    req_id TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    tool_name TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_created ON tool_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tool_req ON tool_logs(req_id);
CREATE INDEX IF NOT EXISTS idx_tool_run ON tool_logs(run_id);

CREATE TABLE IF NOT EXISTS workflows (
    wf_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_nodes (
    nd_id TEXT PRIMARY KEY,
    wf_id TEXT NOT NULL,
    node_type TEXT NOT NULL,        -- url | folder | prompt | skill | wa
    label TEXT NOT NULL,
    skill TEXT NOT NULL DEFAULT '', -- /pdf | /docx | /xlsx | /pptx | /md | /txt
    config_json TEXT NOT NULL DEFAULT '{}',
    prompt TEXT NOT NULL DEFAULT '',
    pos_x REAL NOT NULL DEFAULT 80,
    pos_y REAL NOT NULL DEFAULT 80,
    FOREIGN KEY(wf_id) REFERENCES workflows(wf_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_nodes_wf ON workflow_nodes(wf_id);

CREATE TABLE IF NOT EXISTS node_credentials (
    nd_id TEXT PRIMARY KEY,
    wf_id TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    enc_password TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_node_creds_wf ON node_credentials(wf_id);

CREATE TABLE IF NOT EXISTS workflow_edges (
    ed_id TEXT PRIMARY KEY,
    wf_id TEXT NOT NULL,
    source_nd_id TEXT NOT NULL,
    target_nd_id TEXT NOT NULL,
    condition_mode TEXT NOT NULL DEFAULT 'always', -- always | contains | not_contains
    condition_value TEXT NOT NULL DEFAULT '',
    UNIQUE(wf_id, source_nd_id, target_nd_id),
    FOREIGN KEY(wf_id) REFERENCES workflows(wf_id) ON DELETE CASCADE,
    FOREIGN KEY(source_nd_id) REFERENCES workflow_nodes(nd_id) ON DELETE CASCADE,
    FOREIGN KEY(target_nd_id) REFERENCES workflow_nodes(nd_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_edges_wf ON workflow_edges(wf_id);

CREATE TABLE IF NOT EXISTS files (
    file_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    ext TEXT NOT NULL,
    full_path TEXT NOT NULL UNIQUE,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    source_kind TEXT NOT NULL DEFAULT 'manual', -- skill | ego | manual | scan
    req_id TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_created ON files(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_files_cat ON files(category);

CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
    file_id UNINDEXED,
    name,
    category,
    notes
);

CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id TEXT PRIMARY KEY,
    wf_id TEXT NOT NULL,
    req_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,           -- running | success | error | cancelled
    attempt_count INTEGER NOT NULL DEFAULT 1,
    current_nd_id TEXT NOT NULL DEFAULT '',
    current_node_label TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT '',            -- '' | needs_ai_plan | needs_ai_action | waiting_wa_report | needs_user_login
    completed_nodes INTEGER NOT NULL DEFAULT 0,
    total_nodes INTEGER NOT NULL DEFAULT 0,
    resumed_from_nd_id TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    fix_hint TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(wf_id) REFERENCES workflows(wf_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_runs_wf ON workflow_runs(wf_id);
CREATE INDEX IF NOT EXISTS idx_runs_started ON workflow_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS workflow_run_steps (
    stp_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    nd_id TEXT NOT NULL,
    req_id TEXT NOT NULL DEFAULT '',
    step_order INTEGER NOT NULL DEFAULT 0,
    node_type TEXT NOT NULL,
    label TEXT NOT NULL,
    status TEXT NOT NULL,           -- pending | running | success | error | skipped
    attempt_count INTEGER NOT NULL DEFAULT 1,
    output_text TEXT NOT NULL DEFAULT '',
    output_file_id TEXT NOT NULL DEFAULT '',
    output_file_path TEXT NOT NULL DEFAULT '',
    proof_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    fix_hint TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(run_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_steps_run ON workflow_run_steps(run_id);

CREATE TABLE IF NOT EXISTS wa_deliveries (
    wa_id TEXT PRIMARY KEY,
    req_id TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    file_id TEXT NOT NULL DEFAULT '',
    recipient_phone TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,             -- text | document | image
    caption TEXT NOT NULL DEFAULT '',
    file_path TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,           -- queued | sent | error
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wa_created ON wa_deliveries(created_at DESC);

CREATE TABLE IF NOT EXISTS conversation_logs (
    conv_id TEXT PRIMARY KEY,
    category TEXT NOT NULL DEFAULT 'mcp',   -- mcp | automation | ego | wa | system
    actor TEXT NOT NULL DEFAULT 'system',   -- xiaozhi | xiaodesk | engine | wa | user
    direction TEXT NOT NULL DEFAULT 'internal', -- in | out | internal
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'info',    -- ok | info | warn | error | pending | confirmed
    duration_ms INTEGER NOT NULL DEFAULT 0,
    req_id TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    nd_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conv_created ON conversation_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_conv_cat ON conversation_logs(category);

CREATE TABLE IF NOT EXISTS recordings (
    rec_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'esp32',        -- esp32 | pc_mic | upload
    device_id TEXT NOT NULL DEFAULT '',
    file_path TEXT NOT NULL,
    audio_format TEXT NOT NULL DEFAULT 'ogg',    -- ogg | wav | webm | mp3
    duration_sec REAL NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'recording',    -- recording | saved | error
    transcript TEXT NOT NULL DEFAULT '',
    transcript_status TEXT NOT NULL DEFAULT 'none', -- none | processing | done | error
    transcript_engine TEXT NOT NULL DEFAULT '',
    transcript_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rec_created ON recordings(created_at DESC);
"""


class XiaoDeskDatabase:
    """Thread-safe SQLite store powering workflows, FTS5 file index, WA output logs, and ID tracing."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path).resolve()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.executescript(_SCHEMA_SQL)
            self._migrate_schema()
            self._conn.commit()
        self._seed_default_workflow()

    def _migrate_schema(self) -> None:
        """Safely upgrade existing local SQLite databases in-place without losing history."""
        run_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(workflow_runs)").fetchall()}
        run_adds = {
            "attempt_count": "INTEGER NOT NULL DEFAULT 1",
            "current_nd_id": "TEXT NOT NULL DEFAULT ''",
            "current_node_label": "TEXT NOT NULL DEFAULT ''",
            "phase": "TEXT NOT NULL DEFAULT ''",
            "completed_nodes": "INTEGER NOT NULL DEFAULT 0",
            "total_nodes": "INTEGER NOT NULL DEFAULT 0",
            "resumed_from_nd_id": "TEXT NOT NULL DEFAULT ''",
            "fix_hint": "TEXT NOT NULL DEFAULT ''",
            "updated_at": "TEXT NOT NULL DEFAULT ''",
        }
        for col, ddl in run_adds.items():
            if col not in run_cols:
                self._conn.execute(f"ALTER TABLE workflow_runs ADD COLUMN {col} {ddl}")

        step_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(workflow_run_steps)").fetchall()}
        step_adds = {
            "step_order": "INTEGER NOT NULL DEFAULT 0",
            "attempt_count": "INTEGER NOT NULL DEFAULT 1",
            "proof_json": "TEXT NOT NULL DEFAULT '{}'",
            "fix_hint": "TEXT NOT NULL DEFAULT ''",
            "updated_at": "TEXT NOT NULL DEFAULT ''",
        }
        for col, ddl in step_adds.items():
            if col not in step_cols:
                self._conn.execute(f"ALTER TABLE workflow_run_steps ADD COLUMN {col} {ddl}")

        edge_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(workflow_edges)").fetchall()}
        if "condition_mode" not in edge_cols:
            self._conn.execute("ALTER TABLE workflow_edges ADD COLUMN condition_mode TEXT NOT NULL DEFAULT 'always'")
        if "condition_value" not in edge_cols:
            self._conn.execute("ALTER TABLE workflow_edges ADD COLUMN condition_value TEXT NOT NULL DEFAULT ''")

    @property
    def db_path(self) -> Path:
        return self._db_path

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def _seed_default_workflow(self) -> None:
        with self._lock:
            cnt = self._conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0]
            if cnt > 0:
                return
        self.save_workflow(
            name="Template: Riset Web → PDF → WhatsApp",
            description="Template siap pakai (3 node): buka URL di Ego Lite, buat laporan /pdf, lalu kirim ke nomor WA output Anda.",
            nodes=[
                {
                    "nd_id": "nd_demo0001",
                    "node_type": "url",
                    "label": "1. Buka Web",
                    "config": {"url": "https://example.com"},
                    "prompt": "Ambil ringkasan isi halaman utama.",
                    "pos_x": 24,
                    "pos_y": 140,
                },
                {
                    "nd_id": "nd_demo0002",
                    "node_type": "skill",
                    "label": "2. Buat PDF",
                    "skill": "/pdf",
                    "config": {"title": "Laporan Ringkas XiaoDesk"},
                    "prompt": "Jadikan hasil node 1 sebagai laporan PDF rapi.",
                    "pos_x": 274,
                    "pos_y": 140,
                },
                {
                    "nd_id": "nd_demo0003",
                    "node_type": "wa",
                    "label": "3. Kirim WA",
                    "config": {},
                    "prompt": "Berikut hasil PDF otomatis dari XiaoDesk.",
                    "pos_x": 524,
                    "pos_y": 140,
                },
            ],
            edges=[
                {"ed_id": "ed_demo0001", "source_nd_id": "nd_demo0001", "target_nd_id": "nd_demo0002"},
                {"ed_id": "ed_demo0002", "source_nd_id": "nd_demo0002", "target_nd_id": "nd_demo0003"},
            ],
            wf_id="wf_demo0001",
        )

    # --- Settings (DPAPI-encrypted secrets) ---

    def set_setting(self, key: str, value: Any, *, is_secret: bool = False) -> None:
        raw = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        stored = encrypt_secret(raw) if is_secret else raw
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value, is_secret, updated_at) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, is_secret=excluded.is_secret, updated_at=excluded.updated_at",
                (key, stored, 1 if is_secret else 0, now),
            )
            self._conn.commit()

    def get_setting(self, key: str, default: Any = None, *, is_json: bool = False) -> Any:
        with self._lock:
            row = self._conn.execute("SELECT value, is_secret FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        raw = decrypt_secret(row["value"]) if row["is_secret"] else row["value"]
        if is_json:
            try:
                return json.loads(raw)
            except Exception:
                return default
        return raw

    def delete_setting(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            self._conn.commit()

    # --- Logging & ID Tracing ---

    def log_request(self, req_id: str, method: str, path: str, status_code: int, duration_ms: int, error: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO request_logs(req_id, method, path, status_code, duration_ms, ok, error, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    req_id,
                    method,
                    path[:200],
                    int(status_code),
                    max(0, int(duration_ms)),
                    1 if 200 <= int(status_code) < 400 else 0,
                    safe_log_text(error, 300),
                    _now_iso(),
                ),
            )
            self._conn.commit()

    def log_tool(
        self,
        tool_name: str,
        *,
        status: str = "ok",
        duration_ms: int = 0,
        summary: str = "",
        error: str = "",
        req_id: str = "",
        run_id: str = "",
    ) -> str:
        log_id = new_id("log")
        with self._lock:
            self._conn.execute(
                "INSERT INTO tool_logs(log_id, req_id, run_id, tool_name, status, duration_ms, summary, error, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    log_id,
                    req_id,
                    run_id,
                    tool_name,
                    status,
                    max(0, int(duration_ms)),
                    safe_log_text(summary, 240),
                    safe_log_text(error, 320),
                    _now_iso(),
                ),
            )
            self._conn.commit()
        return log_id

    def sync_cli_tool_logs(self, log_dir: Path, *, max_lines: int = 250) -> int:
        """Import recent CLI/voice tool calls from Documents\\XiaoDesk\\Log\\tool_calls.jsonl (deduped)."""
        import hashlib

        log_file = Path(log_dir) / "tool_calls.jsonl"
        if not log_file.is_file():
            return 0
        try:
            raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-max_lines:]
        except OSError:
            return 0
        rows: list[tuple] = []
        for idx, raw in enumerate(raw_lines):
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            ts = str(obj.get("ts") or "")
            tool = str(obj.get("tool") or "unknown")
            status_raw = str(obj.get("status") or "").lower()
            status = "ok" if status_raw in ("ok", "success") else "error"
            dur = max(0, int(obj.get("duration_ms") or 0))
            summary = safe_log_text(str(obj.get("summary") or ""), 240)
            error = safe_log_text(str(obj.get("error") or ""), 320)
            digest = hashlib.sha1(f"{ts}|{tool}|{status}|{dur}|{summary}|{idx}".encode("utf-8")).hexdigest()[:8]
            log_id = f"log_{digest}"
            rows.append((log_id, "", "cli_xiaozhi", tool, status, dur, summary, error, ts or _now_iso()))
        if not rows:
            return 0
        with self._lock:
            cur = self._conn.executemany(
                "INSERT OR IGNORE INTO tool_logs(log_id, req_id, run_id, tool_name, status, duration_ms, summary, error, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def list_recent_logs(self, *, limit: int = 80, only_failed: bool = False) -> dict[str, Any]:
        lim = max(1, min(int(limit or 80), 300))
        with self._lock:
            if only_failed:
                tools = self._conn.execute(
                    "SELECT * FROM tool_logs WHERE status != 'ok' ORDER BY created_at DESC LIMIT ?", (lim,)
                ).fetchall()
                reqs = self._conn.execute(
                    "SELECT * FROM request_logs WHERE ok = 0 ORDER BY created_at DESC LIMIT ?", (lim,)
                ).fetchall()
            else:
                tools = self._conn.execute(
                    "SELECT * FROM tool_logs ORDER BY created_at DESC LIMIT ?", (lim,)
                ).fetchall()
                reqs = self._conn.execute(
                    "SELECT * FROM request_logs ORDER BY created_at DESC LIMIT ?", (lim,)
                ).fetchall()
        return {
            "tool_logs": [dict(r) for r in tools],
            "request_logs": [dict(r) for r in reqs],
        }

    def log_conversation(
        self,
        *,
        category: str = "mcp",
        actor: str = "system",
        direction: str = "internal",
        title: str,
        detail: str = "",
        status: str = "info",
        duration_ms: int = 0,
        req_id: str = "",
        run_id: str = "",
        nd_id: str = "",
    ) -> str:
        """Record a redacted AI/system conversation or behind-the-scenes step event."""
        conv_id = new_id("msg")
        with self._lock:
            self._conn.execute(
                "INSERT INTO conversation_logs(conv_id, category, actor, direction, title, detail, status, duration_ms, req_id, run_id, nd_id, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    conv_id,
                    str(category or "mcp")[:30],
                    str(actor or "system")[:30],
                    str(direction or "internal")[:16],
                    safe_log_text(title, 220),
                    safe_log_text(detail, 1800),
                    str(status or "info")[:20],
                    max(0, int(duration_ms or 0)),
                    str(req_id or "")[:64],
                    str(run_id or "")[:64],
                    str(nd_id or "")[:64],
                    _now_iso(),
                ),
            )
            self._conn.commit()
        return conv_id

    def list_conversation_logs(
        self,
        *,
        category: str = "",
        query: str = "",
        limit: int = 150,
    ) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 150), 400))
        cat = str(category or "").strip().lower()
        q = str(query or "").strip()
        clauses: list[str] = []
        params: list[Any] = []
        if cat and cat != "all":
            if cat == "error":
                clauses.append("(status = 'error' OR status = 'warn')")
            else:
                clauses.append("category = ?")
                params.append(cat)
        if q:
            like = f"%{q}%"
            clauses.append("(title LIKE ? OR detail LIKE ? OR req_id LIKE ? OR run_id LIKE ? OR actor LIKE ?)")
            params.extend([like, like, like, like, like])
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM conversation_logs {where_sql} ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (*params, lim),
            ).fetchall()
        return [dict(r) for r in rows]

    def clear_conversation_logs(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM conversation_logs")
            self._conn.commit()
            return int(cur.rowcount or 0)

    def backfill_conversation_logs(self) -> int:
        """Idempotently populate conversation_logs from existing tool_logs, run steps, and WA deliveries."""
        import hashlib

        rows: list[tuple] = []
        with self._lock:
            t_rows = self._conn.execute(
                "SELECT log_id, req_id, run_id, tool_name, status, duration_ms, summary, error, created_at "
                "FROM tool_logs ORDER BY created_at DESC LIMIT 100"
            ).fetchall()
            for r in t_rows:
                tool = str(r["tool_name"] or "unknown")
                cat = "automation" if tool.startswith("automation.") else ("ego" if tool.startswith("ego.") else ("wa" if "wa" in tool else "mcp"))
                actor = "xiaozhi" if str(r["run_id"] or "") == "cli_xiaozhi" else "xiaodesk"
                ok = str(r["status"] or "") == "ok"
                cid = "msg_t_" + hashlib.sha1(str(r["log_id"]).encode("utf-8")).hexdigest()[:10]
                detail = safe_log_text(str(r["error"] or r["summary"] or ""), 1200)
                rows.append((
                    cid, cat, actor, "in" if not ok else "out",
                    safe_log_text(f"Tool {tool} ({'OK' if ok else 'GAGAL'})", 220),
                    detail, "ok" if ok else "error", max(0, int(r["duration_ms"] or 0)),
                    str(r["req_id"] or ""), str(r["run_id"] or ""), "", str(r["created_at"] or _now_iso()),
                ))

            s_rows = self._conn.execute(
                "SELECT stp_id, run_id, nd_id, req_id, step_order, node_type, label, status, error, output_text, duration_ms, created_at "
                "FROM workflow_run_steps ORDER BY created_at DESC LIMIT 40"
            ).fetchall()
            for r in s_rows:
                st = str(r["status"] or "pending")
                mapped = "confirmed" if st == "success" else ("error" if st == "error" else ("warn" if st == "paused" else "info"))
                cid = "msg_s_" + hashlib.sha1(f"{r['stp_id']}|{st}".encode("utf-8")).hexdigest()[:10]
                detail = safe_log_text(str(r["error"] or r["output_text"] or ""), 1000)
                rows.append((
                    cid, "wa" if r["node_type"] == "wa" else "automation", "engine", "internal",
                    safe_log_text(f"Node #{r['step_order']} {r['label']} → {st}", 220),
                    detail, mapped, max(0, int(r["duration_ms"] or 0)),
                    str(r["req_id"] or ""), str(r["run_id"] or ""), str(r["nd_id"] or ""), str(r["created_at"] or _now_iso()),
                ))

            w_rows = self._conn.execute(
                "SELECT wa_id, req_id, run_id, kind, status, caption, error, created_at "
                "FROM wa_deliveries ORDER BY created_at DESC LIMIT 30"
            ).fetchall()
            for r in w_rows:
                ok = str(r["status"] or "") == "sent"
                cid = "msg_w_" + hashlib.sha1(str(r["wa_id"]).encode("utf-8")).hexdigest()[:10]
                detail = safe_log_text(str(r["error"] or r["caption"] or ""), 1200)
                rows.append((
                    cid, "wa", "wa", "out",
                    safe_log_text(f"WhatsApp {r['kind']} ({r['wa_id']}): {'Terkirim' if ok else 'Gagal'}", 220),
                    detail, "confirmed" if ok else "error", 0,
                    str(r["req_id"] or ""), str(r["run_id"] or ""), "", str(r["created_at"] or _now_iso()),
                ))

            if not rows:
                return 0
            cur = self._conn.executemany(
                "INSERT OR IGNORE INTO conversation_logs(conv_id, category, actor, direction, title, detail, status, duration_ms, req_id, run_id, nd_id, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def trace_id(self, target_id: str) -> dict[str, Any]:
        """Trace any ID (req_, run_, stp_, wf_, nd_, file_, wa_, log_) across all tables."""
        tid = (target_id or "").strip()
        if not tid:
            return {"found": False, "id": "", "message": "Masukkan ID yang ingin dilacak."}
        with self._lock:
            req_rows = [dict(r) for r in self._conn.execute("SELECT * FROM request_logs WHERE req_id = ?", (tid,)).fetchall()]
            run_rows = [dict(r) for r in self._conn.execute("SELECT * FROM workflow_runs WHERE run_id = ? OR req_id = ? OR wf_id = ? ORDER BY started_at DESC LIMIT 20", (tid, tid, tid)).fetchall()]
            step_rows = [dict(r) for r in self._conn.execute("SELECT * FROM workflow_run_steps WHERE stp_id = ? OR run_id = ? OR req_id = ? OR nd_id = ? OR output_file_id = ? ORDER BY created_at ASC LIMIT 50", (tid, tid, tid, tid, tid)).fetchall()]
            tool_rows = [dict(r) for r in self._conn.execute("SELECT * FROM tool_logs WHERE log_id = ? OR req_id = ? OR run_id = ? ORDER BY created_at ASC LIMIT 50", (tid, tid, tid)).fetchall()]
            file_rows = [dict(r) for r in self._conn.execute("SELECT * FROM files WHERE file_id = ? OR req_id = ? OR run_id = ? ORDER BY updated_at DESC LIMIT 30", (tid, tid, tid)).fetchall()]
            wa_rows = [dict(r) for r in self._conn.execute("SELECT * FROM wa_deliveries WHERE wa_id = ? OR req_id = ? OR run_id = ? OR file_id = ? ORDER BY created_at DESC LIMIT 30", (tid, tid, tid, tid)).fetchall()]
        found = any((req_rows, run_rows, step_rows, tool_rows, file_rows, wa_rows))
        return {
            "found": found,
            "id": tid,
            "requests": req_rows,
            "runs": run_rows,
            "steps": step_rows,
            "tool_logs": tool_rows,
            "files": file_rows,
            "wa_deliveries": wa_rows,
        }

    # --- Files + FTS5 ---

    def _fts_upsert(self, file_id: str, name: str, category: str, notes: str) -> None:
        self._conn.execute("DELETE FROM files_fts WHERE file_id = ?", (file_id,))
        self._conn.execute(
            "INSERT INTO files_fts(file_id, name, category, notes) VALUES(?, ?, ?, ?)",
            (file_id, name, category, notes),
        )

    def upsert_file(
        self,
        full_path: Path | str,
        *,
        category: str,
        source_kind: str = "skill",
        req_id: str = "",
        run_id: str = "",
        notes: str = "",
        file_id: str = "",
    ) -> dict[str, Any]:
        p = Path(full_path).resolve()
        size = int(p.stat().st_size) if p.is_file() else 0
        now = _now_iso()
        ext = p.suffix.lower().lstrip(".") or "file"
        with self._lock:
            existing = self._conn.execute("SELECT file_id FROM files WHERE full_path = ?", (str(p),)).fetchone()
            fid = str(existing["file_id"]) if existing else (file_id or new_id("file"))
            if existing:
                self._conn.execute(
                    "UPDATE files SET name=?, category=?, ext=?, size_bytes=?, source_kind=?, "
                    "req_id=CASE WHEN ?!='' THEN ? ELSE req_id END, "
                    "run_id=CASE WHEN ?!='' THEN ? ELSE run_id END, "
                    "notes=CASE WHEN ?!='' THEN ? ELSE notes END, updated_at=? WHERE file_id=?",
                    (p.name, category, ext, size, source_kind, req_id, req_id, run_id, run_id, notes, notes, now, fid),
                )
            else:
                self._conn.execute(
                    "INSERT INTO files(file_id, name, category, ext, full_path, size_bytes, source_kind, req_id, run_id, notes, created_at, updated_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (fid, p.name, category, ext, str(p), size, source_kind, req_id, run_id, safe_log_text(notes, 300), now, now),
                )
            self._fts_upsert(fid, p.name, category, safe_log_text(notes, 300))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM files WHERE file_id = ?", (fid,)).fetchone()
            return dict(row)

    def sync_output_dir(self, output_dir: Path) -> int:
        """Index newly created files in Output/ into SQLite + FTS5 without clobbering existing metadata."""
        from src.utils.user_hub import scan_output_files

        scanned = scan_output_files(output_dir, limit=500)
        count = 0
        with self._lock:
            existing_rows = {
                str(r["full_path"]): int(r["size_bytes"] or 0)
                for r in self._conn.execute("SELECT full_path, size_bytes FROM files").fetchall()
            }
        for item in scanned:
            full_resolved = str(Path(item["full_path"]).resolve())
            if full_resolved in existing_rows:
                if existing_rows[full_resolved] != int(item.get("size_bytes") or 0):
                    with self._lock:
                        self._conn.execute(
                            "UPDATE files SET size_bytes=?, updated_at=? WHERE full_path=?",
                            (int(item.get("size_bytes") or 0), _now_iso(), full_resolved),
                        )
                        self._conn.commit()
                continue
            self.upsert_file(item["full_path"], category=item["category"], source_kind="scan")
            count += 1
        return count

    def _category_sql(self, cat: str, alias: str = "") -> tuple[str, list[Any]]:
        prefix = f"{alias}." if alias else ""
        low = cat.strip().lower()
        if not low or low == "all":
            return "", []
        if low in ("md/txt", "md_txt", "text"):
            return f"LOWER({prefix}ext) IN ('md', 'txt')", []
        if low in ("pdf", "docx", "xlsx", "pptx", "md", "txt"):
            return f"LOWER({prefix}ext) = ?", [low]
        return f"(LOWER({prefix}category) = LOWER(?) OR LOWER({prefix}ext) = LOWER(?))", [cat, cat]

    def search_files(self, query: str = "", *, category: str = "", limit: int = 100) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 100), 300))
        q = (query or "").strip()
        cat = (category or "").strip()
        with self._lock:
            if q:
                # Safe FTS5 prefix query stripped of syntax operators
                safe_tokens = ["".join(ch for ch in tok if ch.isalnum() or ch in "_-") for tok in q.split()]
                safe_tokens = [t for t in safe_tokens if t]
                if safe_tokens:
                    fts_query = " ".join(f"{t}*" for t in safe_tokens)
                    try:
                        sql = (
                            "SELECT f.* FROM files_fts idx "
                            "JOIN files f ON f.file_id = idx.file_id "
                            "WHERE files_fts MATCH ? "
                        )
                        params: list[Any] = [fts_query]
                        cat_sql, cat_params = self._category_sql(cat, alias="f")
                        if cat_sql:
                            sql += f"AND {cat_sql} "
                            params.extend(cat_params)
                        sql += "ORDER BY f.updated_at DESC LIMIT ?"
                        params.append(lim)
                        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]
                    except sqlite3.OperationalError:
                        pass
                like = f"%{q}%"
                sql = "SELECT * FROM files WHERE (name LIKE ? OR category LIKE ? OR notes LIKE ?)"
                params = [like, like, like]
                cat_sql, cat_params = self._category_sql(cat)
                if cat_sql:
                    sql += f" AND {cat_sql}"
                    params.extend(cat_params)
                sql += " ORDER BY updated_at DESC LIMIT ?"
                params.append(lim)
                return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

            cat_sql, cat_params = self._category_sql(cat)
            if cat_sql:
                rows = self._conn.execute(
                    f"SELECT * FROM files WHERE {cat_sql} ORDER BY updated_at DESC LIMIT ?",
                    [*cat_params, lim],
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM files ORDER BY updated_at DESC LIMIT ?", (lim,)
                ).fetchall()
            return [dict(r) for r in rows]

    def get_file(self, file_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM files WHERE file_id = ?", (file_id,)).fetchone()
            return dict(row) if row else None

    def delete_file_record(self, file_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM files WHERE file_id = ?", (file_id,)).fetchone()
            if row is None:
                return None
            self._conn.execute("DELETE FROM files_fts WHERE file_id = ?", (file_id,))
            self._conn.execute("DELETE FROM files WHERE file_id = ?", (file_id,))
            self._conn.commit()
            return dict(row)

    # --- Workflows (DAG Automation) ---

    def list_workflows(self) -> list[dict[str, Any]]:
        """Ordered stably by SQLite rowid ASC so 'Automation 1', 'Automation 2' never shift."""
        with self._lock:
            wfs = [dict(r) for r in self._conn.execute("SELECT * FROM workflows ORDER BY rowid ASC").fetchall()]
            for idx, wf in enumerate(wfs, start=1):
                wf["index"] = idx
                wf["voice_trigger"] = f"automation {idx}"
                wf["node_count"] = self._conn.execute("SELECT COUNT(*) FROM workflow_nodes WHERE wf_id = ?", (wf["wf_id"],)).fetchone()[0]
                wf["edge_count"] = self._conn.execute("SELECT COUNT(*) FROM workflow_edges WHERE wf_id = ?", (wf["wf_id"],)).fetchone()[0]
                last_run = self._conn.execute(
                    "SELECT run_id, status, attempt_count, current_node_label, completed_nodes, total_nodes, error, fix_hint, started_at, updated_at "
                    "FROM workflow_runs WHERE wf_id = ? ORDER BY started_at DESC LIMIT 1",
                    (wf["wf_id"],),
                ).fetchone()
                wf["last_run"] = dict(last_run) if last_run else None
            return wfs

    def resolve_workflow_target(self, target: str) -> tuple[dict[str, Any] | None, int]:
        """Match 'automation 1', 'automation satu', '2', exact wf_id, or name substring."""
        import re

        raw = str(target or "").strip()
        wfs = self.list_workflows()
        if not wfs or not raw:
            return None, 0

        # Exact wf_id match
        for w in wfs:
            if w["wf_id"].lower() == raw.lower():
                return self.get_workflow(w["wf_id"]), int(w["index"])

        low = raw.lower()
        indo_nums = {
            "satu": 1, "pertama": 1, "one": 1,
            "dua": 2, "kedua": 2, "two": 2,
            "tiga": 3, "ketiga": 3, "three": 3,
            "empat": 4, "keempat": 4, "four": 4,
            "lima": 5, "kelima": 5, "five": 5,
            "enam": 6, "tujuh": 7, "delapan": 8, "sembilan": 9, "sepuluh": 10,
        }
        # Exact name match first
        for w in wfs:
            if w["name"].lower() == low:
                return self.get_workflow(w["wf_id"]), int(w["index"])
        # Name substring match (if specific)
        name_hits = [w for w in wfs if low in w["name"].lower() and not low.isdigit()]
        if len(name_hits) == 1:
            return self.get_workflow(name_hits[0]["wf_id"]), int(name_hits[0]["index"])

        # Number match ("1", "automation 1", "automasi satu", "no 2")
        m = re.search(r"\b(\d+)\b", low)
        chosen_idx = int(m.group(1)) if m else 0
        if not chosen_idx:
            for word, num in indo_nums.items():
                if re.search(rf"\b{word}\b", low):
                    chosen_idx = num
                    break
        if 1 <= chosen_idx <= len(wfs):
            chosen = wfs[chosen_idx - 1]
            return self.get_workflow(chosen["wf_id"]), int(chosen["index"])

        if name_hits:
            return self.get_workflow(name_hits[0]["wf_id"]), int(name_hits[0]["index"])
        return None, 0

    def get_workflow(self, wf_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM workflows WHERE wf_id = ?", (wf_id,)).fetchone()
            if row is None:
                return None
            wf = dict(row)
            cred_rows = {
                str(r["nd_id"]): r
                for r in self._conn.execute(
                    "SELECT nd_id, email, enc_password, updated_at FROM node_credentials WHERE wf_id = ?",
                    (wf_id,),
                ).fetchall()
            }
            nodes = []
            for n in self._conn.execute("SELECT * FROM workflow_nodes WHERE wf_id = ? ORDER BY pos_x ASC, pos_y ASC", (wf_id,)).fetchall():
                nd = dict(n)
                try:
                    raw_cfg = json.loads(nd.pop("config_json") or "{}")
                except Exception:
                    raw_cfg = {}
                cfg = {
                    k: v
                    for k, v in (raw_cfg if isinstance(raw_cfg, dict) else {}).items()
                    if k not in ("login_password", "password", "clear_login_password", "secret", "enc_password")
                }
                crow = cred_rows.get(str(nd.get("nd_id") or ""))
                if crow is not None:
                    if not str(cfg.get("login_email") or "").strip() and str(crow["email"] or "").strip():
                        cfg["login_email"] = str(crow["email"]).strip()
                    cfg["has_login_password"] = bool(str(crow["enc_password"] or "").strip())
                else:
                    cfg["has_login_password"] = False
                nd["config"] = cfg
                nodes.append(nd)
            edges = [dict(e) for e in self._conn.execute("SELECT * FROM workflow_edges WHERE wf_id = ?", (wf_id,)).fetchall()]
            wf["nodes"] = nodes
            wf["edges"] = edges
            return wf

    def set_node_credential(
        self,
        nd_id: str,
        *,
        wf_id: str = "",
        email: str = "",
        password: str = "",
        clear_password: bool = False,
    ) -> dict[str, Any]:
        """Store or update DPAPI-encrypted per-node credentials; never returns plaintext password."""
        clean_nid = str(nd_id or "").strip()
        if not clean_nid:
            return {"nd_id": "", "email": "", "has_password": False}
        clean_email = str(email or "").strip()[:160]
        raw_pw = str(password or "")
        now = _now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT email, enc_password FROM node_credentials WHERE nd_id = ?",
                (clean_nid,),
            ).fetchone()
            existing_enc = str(existing["enc_password"] or "") if existing else ""
            if clear_password:
                final_enc = ""
            elif raw_pw != "":
                final_enc = encrypt_secret(raw_pw)
            else:
                final_enc = existing_enc
            if not clean_email and not final_enc:
                self._conn.execute("DELETE FROM node_credentials WHERE nd_id = ?", (clean_nid,))
            else:
                self._conn.execute(
                    "INSERT INTO node_credentials(nd_id, wf_id, email, enc_password, updated_at) "
                    "VALUES(?, ?, ?, ?, ?) "
                    "ON CONFLICT(nd_id) DO UPDATE SET wf_id=excluded.wf_id, email=excluded.email, "
                    "enc_password=excluded.enc_password, updated_at=excluded.updated_at",
                    (clean_nid, str(wf_id or "").strip(), clean_email, final_enc, now),
                )
            self._conn.commit()
            return {
                "nd_id": clean_nid,
                "email": clean_email,
                "has_password": bool(final_enc),
                "updated_at": now,
            }

    def get_node_credential_meta(self, nd_id: str) -> dict[str, Any]:
        """Return safe credential metadata (email + has_password boolean only, NEVER password)."""
        clean_nid = str(nd_id or "").strip()
        if not clean_nid:
            return {"nd_id": "", "email": "", "has_password": False}
        with self._lock:
            row = self._conn.execute(
                "SELECT nd_id, wf_id, email, enc_password, updated_at FROM node_credentials WHERE nd_id = ?",
                (clean_nid,),
            ).fetchone()
            if row is None:
                return {"nd_id": clean_nid, "email": "", "has_password": False}
            return {
                "nd_id": str(row["nd_id"]),
                "wf_id": str(row["wf_id"] or ""),
                "email": str(row["email"] or ""),
                "has_password": bool(str(row["enc_password"] or "").strip()),
                "updated_at": str(row["updated_at"] or ""),
            }

    def resolve_node_credential(self, nd_id: str = "", email: str = "") -> dict[str, str] | None:
        """Internal backend-only resolver returning decrypted password in memory for local browser login."""
        clean_nid = str(nd_id or "").strip()
        clean_email = str(email or "").strip().lower()
        with self._lock:
            row = None
            if clean_nid:
                row = self._conn.execute(
                    "SELECT nd_id, email, enc_password FROM node_credentials WHERE nd_id = ?",
                    (clean_nid,),
                ).fetchone()
            if row is None and clean_email:
                row = self._conn.execute(
                    "SELECT nd_id, email, enc_password FROM node_credentials "
                    "WHERE lower(email) = ? AND enc_password != '' ORDER BY updated_at DESC LIMIT 1",
                    (clean_email,),
                ).fetchone()
            if row is None:
                return None
            enc = str(row["enc_password"] or "").strip()
            plain = decrypt_secret(enc) if enc else ""
            if not str(row["email"] or "").strip() and not plain:
                return None
            return {
                "nd_id": str(row["nd_id"]),
                "email": str(row["email"] or "").strip(),
                "password": plain,
            }

    def delete_node_credential(self, nd_id: str) -> None:
        clean_nid = str(nd_id or "").strip()
        if not clean_nid:
            return
        with self._lock:
            self._conn.execute("DELETE FROM node_credentials WHERE nd_id = ?", (clean_nid,))
            self._conn.commit()

    def save_workflow(
        self,
        *,
        name: str,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        description: str = "",
        wf_id: str = "",
    ) -> dict[str, Any]:
        clean_name = (name or "Workflow Baru").strip()[:100]
        now = _now_iso()
        target_wf_id = (wf_id or "").strip() or new_id("wf")

        allowed_types = {"url", "folder", "prompt", "skill", "wa"}
        clean_nodes: list[tuple] = []
        valid_node_ids: set[str] = set()
        pending_creds: list[tuple[str, str, str, bool]] = []
        for idx, n in enumerate(nodes or []):
            ntype = str(n.get("node_type") or "prompt").strip().lower()
            if ntype not in allowed_types:
                raise ValueError(f"Tipe node tidak dikenal: {ntype}")
            nid = str(n.get("nd_id") or "").strip() or new_id("nd")
            if nid in valid_node_ids:
                nid = new_id("nd")
            valid_node_ids.add(nid)
            label = str(n.get("label") or f"Node {idx + 1}").strip()[:60]
            skill = str(n.get("skill") or "").strip().lower()
            raw_cfg = dict(n.get("config")) if isinstance(n.get("config"), dict) else {}
            raw_pw = str(raw_cfg.pop("login_password", "") or raw_cfg.pop("password", "") or "")
            clear_pw = bool(raw_cfg.pop("clear_login_password", False))
            for sec_k in ("secret", "enc_password", "api_key", "token"):
                raw_cfg.pop(sec_k, None)
            login_email = str(raw_cfg.get("login_email") or "").strip()[:160]
            if login_email:
                raw_cfg["login_email"] = login_email
            else:
                raw_cfg.pop("login_email", None)
            pending_creds.append((nid, login_email, raw_pw, clear_pw))
            prompt = clamp_prompt(str(n.get("prompt") or ""))
            px = float(n.get("pos_x", 80 + idx * 280))
            py = float(n.get("pos_y", 120))
            clean_nodes.append((nid, target_wf_id, ntype, label, skill, json.dumps(raw_cfg, ensure_ascii=False), prompt, px, py))

        clean_edges: list[tuple] = []
        seen_pairs: set[tuple[str, str]] = set()
        for e in edges or []:
            src = str(e.get("source_nd_id") or "").strip()
            dst = str(e.get("target_nd_id") or "").strip()
            if not src or not dst or src == dst:
                continue
            if src not in valid_node_ids or dst not in valid_node_ids:
                continue
            if (src, dst) in seen_pairs:
                continue
            seen_pairs.add((src, dst))
            eid = str(e.get("ed_id") or "").strip() or new_id("ed")
            cmode = str(e.get("condition_mode") or "always").strip().lower()
            if cmode not in ("always", "contains", "not_contains"):
                cmode = "always"
            cval = str(e.get("condition_value") or "").strip()[:120]
            clean_edges.append((eid, target_wf_id, src, dst, cmode, cval))

        with self._lock:
            exists = self._conn.execute("SELECT wf_id FROM workflows WHERE wf_id = ?", (target_wf_id,)).fetchone()
            if exists:
                self._conn.execute(
                    "UPDATE workflows SET name=?, description=?, updated_at=? WHERE wf_id=?",
                    (clean_name, description[:300], now, target_wf_id),
                )
            else:
                self._conn.execute(
                    "INSERT INTO workflows(wf_id, name, description, enabled, created_at, updated_at) VALUES(?, ?, ?, 1, ?, ?)",
                    (target_wf_id, clean_name, description[:300], now, now),
                )
            self._conn.execute("DELETE FROM workflow_edges WHERE wf_id = ?", (target_wf_id,))
            self._conn.execute("DELETE FROM workflow_nodes WHERE wf_id = ?", (target_wf_id,))
            self._conn.executemany(
                "INSERT INTO workflow_nodes(nd_id, wf_id, node_type, label, skill, config_json, prompt, pos_x, pos_y) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                clean_nodes,
            )
            self._conn.executemany(
                "INSERT INTO workflow_edges(ed_id, wf_id, source_nd_id, target_nd_id, condition_mode, condition_value) VALUES(?, ?, ?, ?, ?, ?)",
                clean_edges,
            )
            existing_cids = [
                str(r["nd_id"])
                for r in self._conn.execute("SELECT nd_id FROM node_credentials WHERE wf_id = ?", (target_wf_id,)).fetchall()
            ]
            for old_nid in existing_cids:
                if old_nid not in valid_node_ids:
                    self._conn.execute("DELETE FROM node_credentials WHERE nd_id = ?", (old_nid,))
            self._conn.commit()
        for nid, login_email, raw_pw, clear_pw in pending_creds:
            self.set_node_credential(
                nid,
                wf_id=target_wf_id,
                email=login_email,
                password=raw_pw,
                clear_password=clear_pw,
            )
        return self.get_workflow(target_wf_id) or {}

    def delete_workflow(self, wf_id: str) -> bool:
        with self._lock:
            self._conn.execute("DELETE FROM node_credentials WHERE wf_id = ?", (wf_id,))
            cur = self._conn.execute("DELETE FROM workflows WHERE wf_id = ?", (wf_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def create_run(self, wf_id: str, *, req_id: str = "", total_nodes: int = 0) -> str:
        run_id = new_id("run")
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO workflow_runs(run_id, wf_id, req_id, status, attempt_count, total_nodes, started_at, updated_at) "
                "VALUES(?, ?, ?, 'running', 1, ?, ?, ?)",
                (run_id, wf_id, req_id, max(0, int(total_nodes)), now, now),
            )
            self._conn.commit()
        return run_id

    def reopen_run_for_retry(
        self,
        run_id: str,
        *,
        from_nd_id: str,
        total_nodes: int,
        completed_nodes: int,
        req_id: str = "",
    ) -> int:
        """Upgrade an EXISTING run_id in-place for retry/resume (no duplicate history row)."""
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                "UPDATE workflow_runs SET status='running', attempt_count=attempt_count+1, "
                "resumed_from_nd_id=?, total_nodes=?, completed_nodes=?, phase='', "
                "error='', fix_hint='', finished_at='', "
                "req_id=CASE WHEN ?!='' THEN ? ELSE req_id END, updated_at=? WHERE run_id=?",
                (from_nd_id, max(0, int(total_nodes)), max(0, int(completed_nodes)), req_id, req_id, now, run_id),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT attempt_count FROM workflow_runs WHERE run_id = ?", (run_id,)).fetchone()
            return int(row["attempt_count"]) if row else 1

    def update_run_progress(
        self,
        run_id: str,
        *,
        current_nd_id: str = "",
        current_node_label: str = "",
        completed_nodes: int = 0,
        total_nodes: int = 0,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE workflow_runs SET current_nd_id=?, current_node_label=?, completed_nodes=?, total_nodes=?, updated_at=? "
                "WHERE run_id=?",
                (current_nd_id, current_node_label[:80], max(0, int(completed_nodes)), max(0, int(total_nodes)), _now_iso(), run_id),
            )
            self._conn.commit()

    def set_run_phase(self, run_id: str, phase: str) -> None:
        """Persist orchestrator phase so a disconnected session can resume from the exact checkpoint."""
        with self._lock:
            self._conn.execute(
                "UPDATE workflow_runs SET phase=?, updated_at=? WHERE run_id=?",
                (str(phase or "")[:40], _now_iso(), run_id),
            )
            self._conn.commit()

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        summary: str = "",
        error: str = "",
        fix_hint: str = "",
        completed_nodes: int | None = None,
        total_nodes: int | None = None,
        duration_ms: int = 0,
    ) -> None:
        now = _now_iso()
        with self._lock:
            if completed_nodes is not None and total_nodes is not None:
                self._conn.execute(
                    "UPDATE workflow_runs SET status=?, summary=?, error=?, fix_hint=?, completed_nodes=?, total_nodes=?, finished_at=?, updated_at=?, duration_ms=? WHERE run_id=?",
                    (status, safe_log_text(summary, 500), safe_log_text(error, 400), safe_log_text(fix_hint, 300), int(completed_nodes), int(total_nodes), now, now, max(0, int(duration_ms)), run_id),
                )
            else:
                self._conn.execute(
                    "UPDATE workflow_runs SET status=?, summary=?, error=?, fix_hint=?, finished_at=?, updated_at=?, duration_ms=? WHERE run_id=?",
                    (status, safe_log_text(summary, 500), safe_log_text(error, 400), safe_log_text(fix_hint, 300), now, now, max(0, int(duration_ms)), run_id),
                )
            self._conn.commit()

    def record_run_step(
        self,
        *,
        run_id: str,
        nd_id: str,
        node_type: str,
        label: str,
        status: str,
        step_order: int = 0,
        req_id: str = "",
        output_text: str = "",
        output_file_id: str = "",
        output_file_path: str = "",
        proof: dict[str, Any] | None = None,
        error: str = "",
        fix_hint: str = "",
        duration_ms: int = 0,
    ) -> str:
        """Upsert step by (run_id, nd_id) so retries upgrade the step row instead of duplicating."""
        now = _now_iso()
        proof_str = json.dumps(proof or {}, ensure_ascii=False)
        with self._lock:
            existing = self._conn.execute(
                "SELECT stp_id, attempt_count FROM workflow_run_steps WHERE run_id = ? AND nd_id = ? LIMIT 1",
                (run_id, nd_id),
            ).fetchone()
            if existing:
                stp_id = str(existing["stp_id"])
                prev_row = self._conn.execute("SELECT status FROM workflow_run_steps WHERE stp_id = ?", (stp_id,)).fetchone()
                prev_st = str(prev_row["status"]) if prev_row else ""
                next_attempt = int(existing["attempt_count"] or 1)
                # Only increment attempt_count when re-running after a prior terminal state (NOT pending -> running!)
                if status == "running" and prev_st in ("success", "error", "skipped"):
                    next_attempt += 1
                self._conn.execute(
                    "UPDATE workflow_run_steps SET req_id=CASE WHEN ?!='' THEN ? ELSE req_id END, "
                    "step_order=?, node_type=?, label=?, status=?, attempt_count=?, "
                    "output_text=?, output_file_id=?, output_file_path=?, proof_json=?, "
                    "error=?, fix_hint=?, duration_ms=?, updated_at=? WHERE stp_id=?",
                    (
                        req_id,
                        req_id,
                        int(step_order),
                        node_type,
                        label,
                        status,
                        next_attempt,
                        safe_log_text(output_text, 4000),
                        output_file_id,
                        output_file_path,
                        proof_str,
                        safe_log_text(error, 400),
                        safe_log_text(fix_hint, 300),
                        max(0, int(duration_ms)),
                        now,
                        stp_id,
                    ),
                )
                self._conn.commit()
                return stp_id

            stp_id = new_id("stp")
            self._conn.execute(
                "INSERT INTO workflow_run_steps(stp_id, run_id, nd_id, req_id, step_order, node_type, label, status, attempt_count, output_text, output_file_id, output_file_path, proof_json, error, fix_hint, duration_ms, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    stp_id,
                    run_id,
                    nd_id,
                    req_id,
                    int(step_order),
                    node_type,
                    label,
                    status,
                    safe_log_text(output_text, 4000),
                    output_file_id,
                    output_file_path,
                    proof_str,
                    safe_log_text(error, 400),
                    safe_log_text(fix_hint, 300),
                    max(0, int(duration_ms)),
                    now,
                    now,
                ),
            )
            self._conn.commit()
            return stp_id

    def _hydrate_run_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        steps = self._conn.execute(
            "SELECT * FROM workflow_run_steps WHERE run_id = ? ORDER BY step_order ASC, created_at ASC",
            (d["run_id"],),
        ).fetchall()
        hydrated: list[dict[str, Any]] = []
        for s in steps:
            sd = dict(s)
            try:
                sd["proof"] = json.loads(sd.get("proof_json") or "{}")
            except Exception:
                sd["proof"] = {}
            hydrated.append(sd)
        d["steps"] = hydrated
        return d

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT r.*, w.name AS workflow_name FROM workflow_runs r "
                "LEFT JOIN workflows w ON w.wf_id = r.wf_id WHERE r.run_id = ? LIMIT 1",
                (run_id,),
            ).fetchone()
            return self._hydrate_run_dict(row) if row else None

    def list_runs(self, *, wf_id: str = "", limit: int = 30) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 30), 100))
        with self._lock:
            if wf_id:
                runs = self._conn.execute(
                    "SELECT r.*, w.name AS workflow_name FROM workflow_runs r "
                    "LEFT JOIN workflows w ON w.wf_id = r.wf_id WHERE r.wf_id = ? "
                    "ORDER BY r.started_at DESC LIMIT ?",
                    (wf_id, lim),
                ).fetchall()
            else:
                runs = self._conn.execute(
                    "SELECT r.*, w.name AS workflow_name FROM workflow_runs r "
                    "LEFT JOIN workflows w ON w.wf_id = r.wf_id "
                    "ORDER BY r.started_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            return [self._hydrate_run_dict(r) for r in runs]

    # --- WhatsApp output-only deliveries ---

    def record_wa_delivery(
        self,
        *,
        kind: str,
        status: str,
        recipient_phone: str = "",
        caption: str = "",
        file_id: str = "",
        file_path: str = "",
        req_id: str = "",
        run_id: str = "",
        error: str = "",
    ) -> str:
        wa_id = new_id("wa")
        with self._lock:
            self._conn.execute(
                "INSERT INTO wa_deliveries(wa_id, req_id, run_id, file_id, recipient_phone, kind, caption, file_path, status, error, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    wa_id,
                    req_id,
                    run_id,
                    file_id,
                    recipient_phone,
                    kind,
                    safe_log_text(caption, 250),
                    file_path,
                    status,
                    safe_log_text(error, 300),
                    _now_iso(),
                ),
            )
            self._conn.commit()
        return wa_id

    def list_wa_deliveries(self, limit: int = 40) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 40), 200))
        with self._lock:
            rows = self._conn.execute("SELECT * FROM wa_deliveries ORDER BY created_at DESC LIMIT ?", (lim,)).fetchall()
            return [dict(r) for r in rows]

    # --- Voice Recordings (ESP32 & PC Mic) ---

    def next_recording_number(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM recordings").fetchone()
            return int(row["c"] or 0) + 1

    def create_recording(
        self,
        *,
        rec_id: str,
        title: str,
        source: str = "esp32",
        device_id: str = "",
        file_path: str,
        audio_format: str = "ogg",
    ) -> dict[str, Any]:
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO recordings(rec_id, title, source, device_id, file_path, audio_format, status, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, 'recording', ?, ?)",
                (rec_id, title[:160], source[:32], device_id[:64], file_path, audio_format[:16], now, now),
            )
            self._conn.commit()
        return self.get_recording(rec_id) or {}

    def finish_recording(
        self,
        rec_id: str,
        *,
        duration_sec: float = 0.0,
        size_bytes: int = 0,
        status: str = "saved",
    ) -> None:
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET duration_sec=?, size_bytes=?, status=?, updated_at=? WHERE rec_id=?",
                (float(duration_sec or 0.0), int(size_bytes or 0), status[:24], now, rec_id),
            )
            self._conn.commit()

    def list_recordings(self, *, query: str = "", limit: int = 100) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 100), 300))
        q = str(query or "").strip().lower()
        with self._lock:
            if q:
                like = f"%{q}%"
                rows = self._conn.execute(
                    "SELECT * FROM recordings WHERE lower(title) LIKE ? OR lower(transcript) LIKE ? OR lower(device_id) LIKE ? "
                    "ORDER BY created_at DESC LIMIT ?",
                    (like, like, like, lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM recordings ORDER BY created_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_recording(self, rec_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM recordings WHERE rec_id=?", (rec_id,)).fetchone()
            return dict(row) if row else None

    def update_recording_title(self, rec_id: str, title: str) -> dict[str, Any] | None:
        clean = str(title or "").strip()[:160]
        if not clean:
            return None
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET title=?, updated_at=? WHERE rec_id=?",
                (clean, _now_iso(), rec_id),
            )
            self._conn.commit()
        return self.get_recording(rec_id)

    def update_recording_transcript(
        self,
        rec_id: str,
        *,
        transcript: str | None = None,
        status: str | None = None,
        engine: str | None = None,
        error: str | None = None,
    ) -> None:
        sets: list[str] = ["updated_at=?"]
        vals: list[Any] = [_now_iso()]
        if transcript is not None:
            sets.append("transcript=?")
            vals.append(transcript)
        if status is not None:
            sets.append("transcript_status=?")
            vals.append(status[:24])
        if engine is not None:
            sets.append("transcript_engine=?")
            vals.append(engine[:32])
        if error is not None:
            sets.append("transcript_error=?")
            vals.append(safe_log_text(error, 300))
        vals.append(rec_id)
        with self._lock:
            self._conn.execute(f"UPDATE recordings SET {', '.join(sets)} WHERE rec_id=?", tuple(vals))
            self._conn.commit()

    def delete_recording(self, rec_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self.get_recording(rec_id)
            if not rec:
                return None
            self._conn.execute("DELETE FROM recordings WHERE rec_id=?", (rec_id,))
            self._conn.commit()
            return rec

    # --- Maintenance & Storage stats ---

    def prune_old_logs(self, *, days: int = 30) -> int:
        from datetime import timedelta

        cutoff = (datetime.now(timezone.utc).astimezone() - timedelta(days=max(1, int(days)))).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            c1 = self._conn.execute("DELETE FROM request_logs WHERE created_at < ?", (cutoff,)).rowcount
            c2 = self._conn.execute("DELETE FROM tool_logs WHERE created_at < ?", (cutoff,)).rowcount
            self._conn.commit()
        return int(c1 or 0) + int(c2 or 0)

    def vacuum(self) -> dict[str, int]:
        before = int(self._db_path.stat().st_size) if self._db_path.is_file() else 0
        with self._lock:
            self._conn.execute("VACUUM")
            self._conn.commit()
        after = int(self._db_path.stat().st_size) if self._db_path.is_file() else 0
        return {"before_bytes": before, "after_bytes": after, "reclaimed_bytes": max(0, before - after)}

    def counts_summary(self) -> dict[str, int]:
        with self._lock:
            return {
                "workflows": self._conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0],
                "runs": self._conn.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0],
                "files": self._conn.execute("SELECT COUNT(*) FROM files").fetchone()[0],
                "wa_deliveries": self._conn.execute("SELECT COUNT(*) FROM wa_deliveries").fetchone()[0],
                "tool_logs": self._conn.execute("SELECT COUNT(*) FROM tool_logs").fetchone()[0],
                "request_logs": self._conn.execute("SELECT COUNT(*) FROM request_logs").fetchone()[0],
                "recordings": self._conn.execute("SELECT COUNT(*) FROM recordings").fetchone()[0],
            }
