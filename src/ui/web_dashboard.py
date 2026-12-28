"""Ultra-lightweight local web dashboard (stdlib http.server, 127.0.0.1 only, 0 extra deps)."""

from __future__ import annotations

import json
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from src.mcp.tools.memory.service import _parse_frontmatter, redact_secrets
from src.utils.user_hub import (
    ensure_user_hub,
    open_in_file_manager,
    scan_output_files,
)

_DASHBOARD_HTML = r"""<!doctype html>
<html lang="id">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>XiaoDesk — Riwayat, File & Log</title>
  <style>
    :root {
      --bg: #0f172a; --card: #1e293b; --alt: #0b1220; --border: #334155;
      --text: #f8fafc; --muted: #94a3b8; --accent: #3b82f6; --accent2: #2563eb;
      --ok: #22c55e; --ok-bg: #052e16; --err: #ef4444; --err-bg: #450a0a;
      --amber: #f59e0b;
    }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: "Segoe UI", system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); }
    header { padding: 18px 24px; border-bottom: 1px solid var(--border); background: #0b1220; display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }
    h1 { margin: 0; font-size: 20px; }
    .sub { color: var(--muted); font-size: 12px; margin-top: 3px; }
    .header-actions { display: flex; gap: 8px; flex-wrap: wrap; }
    button { background: #334155; color: var(--text); border: 0; border-radius: 7px; padding: 7px 12px; font-size: 12px; cursor: pointer; font-weight: 600; }
    button:hover { background: #475569; }
    button.primary { background: var(--accent); }
    button.primary:hover { background: var(--accent2); }
    button.ok { background: #16a34a; }
    button.ok:hover { background: #15803d; }
    nav { display: flex; gap: 8px; padding: 14px 24px 0; flex-wrap: wrap; }
    nav button { background: var(--card); border: 1px solid var(--border); color: var(--muted); padding: 9px 14px; }
    nav button.active { background: var(--accent); border-color: var(--accent); color: var(--text); }
    main { padding: 16px 24px 32px; max-width: 1180px; }
    .panel { display: none; background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
    .panel.active { display: block; }
    .toolbar { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; align-items: center; }
    input[type="text"], select { background: var(--alt); color: var(--text); border: 1px solid var(--border); border-radius: 7px; padding: 7px 10px; font-size: 13px; }
    input[type="text"] { min-width: 240px; flex: 1; }
    .path-pill { font-family: Consolas, monospace; font-size: 11px; color: var(--muted); background: var(--alt); padding: 5px 8px; border-radius: 6px; border: 1px solid var(--border); }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 9px 8px; border-bottom: 1px solid #263247; vertical-align: top; }
    th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .04em; }
    .badge { display: inline-block; padding: 2px 7px; border-radius: 99px; font-size: 11px; font-weight: 700; background: #0c4a6e; color: #7dd3fc; }
    .badge.ok { background: var(--ok-bg); color: #86efac; }
    .badge.err { background: var(--err-bg); color: #fca5a5; }
    .split { display: grid; grid-template-columns: 320px 1fr; gap: 14px; }
    @media (max-width: 820px) { .split { grid-template-columns: 1fr; } }
    .list-box { background: var(--alt); border: 1px solid var(--border); border-radius: 8px; max-height: 460px; overflow-y: auto; }
    .note-item { padding: 10px 12px; border-bottom: 1px solid #1e293b; cursor: pointer; }
    .note-item:hover, .note-item.active { background: #1e3a5f; }
    .note-title { font-weight: 600; font-size: 13px; }
    .note-meta { font-size: 11px; color: var(--muted); margin-top: 2px; }
    pre { margin: 0; background: var(--alt); border: 1px solid var(--border); border-radius: 8px; padding: 12px; overflow: auto; max-height: 460px; font-family: Consolas, monospace; font-size: 12px; white-space: pre-wrap; word-break: break-word; line-height: 1.5; }
    .toast { position: fixed; right: 20px; bottom: 20px; background: #16a34a; color: #fff; padding: 10px 16px; border-radius: 8px; font-size: 13px; font-weight: 600; display: none; box-shadow: 0 8px 24px rgba(0,0,0,.35); }
    .empty { color: var(--muted); padding: 16px 8px; font-size: 13px; }
    .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
    @media (max-width: 820px) { .grid2 { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>XiaoDesk Dashboard</h1>
      <div class="sub">Rumah data lokal (Output, Riwayat Markdown/Obsidian, &amp; Log Aktivitas aman) — hanya diakses dari 127.0.0.1</div>
    </div>
    <div class="header-actions">
      <button onclick="openFolder('output')">Buka Output</button>
      <button onclick="openFolder('vault')">Buka Riwayat</button>
      <button onclick="openFolder('logs')">Buka Log</button>
      <button class="primary" onclick="loadAll()">Refresh</button>
    </div>
  </header>

  <nav>
    <button class="active" data-tab="files" onclick="switchTab('files')">File Buatan</button>
    <button data-tab="notes" onclick="switchTab('notes')">Riwayat &amp; Catatan</button>
    <button data-tab="logs" onclick="switchTab('logs')">Log Aktivitas</button>
    <button data-tab="habits" onclick="switchTab('habits')">Kebiasaan &amp; Pelajaran</button>
  </nav>

  <main>
    <section id="tab-files" class="panel active">
      <div class="toolbar">
        <input id="file-search" type="text" placeholder="Cari PDF, Excel, Audit, atau nama file..." oninput="renderFiles()" />
        <select id="file-cat" onchange="renderFiles()">
          <option value="">Semua kategori</option>
          <option value="PDF">PDF</option>
          <option value="Excel">Excel</option>
          <option value="Audit">Audit</option>
          <option value="Docs">Docs</option>
          <option value="Lainnya">Lainnya</option>
        </select>
        <span class="path-pill" id="output-path">Output/</span>
      </div>
      <div id="files-container"></div>
    </section>

    <section id="tab-notes" class="panel">
      <div class="toolbar">
        <input id="note-search" type="text" placeholder="Cari catatan, sesi kemarin, atau log harian..." oninput="renderNotes()" />
        <button onclick="copyCurrentNote()">Salin Catatan</button>
        <span class="path-pill" id="vault-path">Riwayat/</span>
      </div>
      <div class="split">
        <div class="list-box" id="notes-list"></div>
        <pre id="note-viewer">Pilih catatan di sebelah kiri untuk membaca isinya.</pre>
      </div>
    </section>

    <section id="tab-logs" class="panel">
      <div class="toolbar">
        <input id="log-search" type="text" placeholder="Cari tool atau ringkasan log..." oninput="renderLogs()" />
        <select id="log-status" onchange="renderLogs()">
          <option value="">Semua status</option>
          <option value="success">Berhasil</option>
          <option value="failed">Gagal</option>
        </select>
        <button class="ok" onclick="copyLogs()">Salin Log</button>
        <span class="path-pill" id="logs-path">Log/</span>
      </div>
      <div id="logs-container"></div>
    </section>

    <section id="tab-habits" class="panel">
      <div class="grid2">
        <div>
          <h3 style="margin-top:0">Profil Kebiasaan (HABITS.md)</h3>
          <pre id="habits-view">Belum ada data.</pre>
        </div>
        <div>
          <h3 style="margin-top:0">Pelajaran Otomatis (AUTO_LESSONS.md)</h3>
          <pre id="lessons-view">Belum ada data.</pre>
        </div>
      </div>
    </section>
  </main>

  <div id="toast" class="toast"></div>

  <script>
    let STATE = { files: [], notes: [], logs: [], paths: {} };
    let CURRENT_NOTE_TEXT = "";

    function esc(s) {
      return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    }
    function toast(msg) {
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.style.display = "block";
      clearTimeout(window._tt);
      window._tt = setTimeout(() => { el.style.display = "none"; }, 1800);
    }
    async function copyText(text, label) {
      try {
        await navigator.clipboard.writeText(text);
        toast(label || "Tersalin!");
      } catch (_) {
        const ta = document.createElement("textarea");
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
        toast(label || "Tersalin!");
      }
    }
    function switchTab(id) {
      document.querySelectorAll("nav button").forEach(b => b.classList.toggle("active", b.dataset.tab === id));
      document.querySelectorAll(".panel").forEach(p => p.classList.toggle("active", p.id === "tab-" + id));
    }
    function fmtBytes(n) {
      if (n < 1024) return n + " B";
      if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
      return (n / 1048576).toFixed(2) + " MB";
    }
    async function openFolder(kind, relPath = "", select = false) {
      const res = await fetch("/api/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind, rel_path: relPath, select }),
      });
      const data = await res.json();
      if (data.status === "success") toast("Dibuka di komputer!");
      else toast(data.message || "Gagal membuka.");
    }
    function renderFiles() {
      const q = document.getElementById("file-search").value.toLowerCase();
      const cat = document.getElementById("file-cat").value;
      const rows = STATE.files.filter(f =>
        (!cat || f.category === cat) &&
        (!q || (f.name + " " + f.rel_path + " " + f.category).toLowerCase().includes(q))
      );
      const host = document.getElementById("files-container");
      if (!rows.length) {
        host.innerHTML = '<div class="empty">Belum ada file di folder Output. Saat Xiaozhi membuat PDF, Excel, Audit, atau MD, semuanya otomatis muncul di sini.</div>';
        return;
      }
      host.innerHTML = "<table><thead><tr><th>File</th><th>Kategori</th><th>Ukuran</th><th>Diubah</th><th>Aksi</th></tr></thead><tbody>" +
        rows.map(f => `<tr>
          <td><strong>${esc(f.name)}</strong><div class="note-meta">${esc(f.rel_path)}</div></td>
          <td><span class="badge">${esc(f.category)}</span></td>
          <td>${fmtBytes(f.size_bytes)}</td>
          <td>${esc(f.modified_at)}</td>
          <td style="white-space:nowrap">
            <button onclick='openFolder("output", ${JSON.stringify(f.rel_path)}, false)'>Buka</button>
            <button onclick='openFolder("output", ${JSON.stringify(f.rel_path)}, true)'>Folder</button>
            <button onclick='copyText(${JSON.stringify(f.full_path)}, "Path tersalin!")'>Salin Path</button>
          </td>
        </tr>`).join("") + "</tbody></table>";
    }
    function renderNotes() {
      const q = document.getElementById("note-search").value.toLowerCase();
      const rows = STATE.notes.filter(n =>
        !q || (n.title + " " + n.path + " " + n.tags + " " + n.snippet).toLowerCase().includes(q)
      );
      const list = document.getElementById("notes-list");
      if (!rows.length) {
        list.innerHTML = '<div class="empty">Belum ada catatan riwayat.</div>';
        return;
      }
      list.innerHTML = rows.map(n => `<div class="note-item" onclick='readNote(${JSON.stringify(n.path)}, this)'>
        <div class="note-title">${esc(n.title)}</div>
        <div class="note-meta">${esc(n.path)} · ${esc(n.updated)}</div>
      </div>`).join("");
    }
    async function readNote(relPath, el) {
      document.querySelectorAll(".note-item").forEach(i => i.classList.remove("active"));
      if (el) el.classList.add("active");
      const res = await fetch("/api/note?path=" + encodeURIComponent(relPath));
      const data = await res.json();
      CURRENT_NOTE_TEXT = data.content || data.message || "";
      document.getElementById("note-viewer").textContent = CURRENT_NOTE_TEXT;
    }
    function copyCurrentNote() {
      if (!CURRENT_NOTE_TEXT) { toast("Pilih catatan dulu."); return; }
      copyText(CURRENT_NOTE_TEXT, "Catatan tersalin!");
    }
    function renderLogs() {
      const q = document.getElementById("log-search").value.toLowerCase();
      const st = document.getElementById("log-status").value;
      const rows = STATE.logs.filter(l =>
        (!st || l.status === st) &&
        (!q || JSON.stringify(l).toLowerCase().includes(q))
      );
      const host = document.getElementById("logs-container");
      if (!rows.length) {
        host.innerHTML = '<div class="empty">Belum ada log aktivitas.</div>';
        return;
      }
      host.innerHTML = "<table><thead><tr><th>Waktu</th><th>Status</th><th>Tool</th><th>Durasi</th><th>Ringkasan / Error</th></tr></thead><tbody>" +
        rows.map(l => `<tr>
          <td style="white-space:nowrap">${esc(l.ts)}</td>
          <td><span class="badge ${l.status === "success" ? "ok" : "err"}">${esc(l.status)}</span></td>
          <td><code>${esc(l.tool)}</code></td>
          <td>${esc(l.duration_ms)} ms</td>
          <td>${esc(l.summary || "")}${l.error ? '<div style="color:#fca5a5">' + esc(l.error) + "</div>" : ""}</td>
        </tr>`).join("") + "</tbody></table>";
    }
    function copyLogs() {
      const text = STATE.logs.map(l => `[${l.ts}] [${String(l.status).toUpperCase()}] ${l.tool} (${l.duration_ms}ms) ${l.summary || ""} ${l.error || ""}`.trim()).join("\n");
      if (!text) { toast("Log masih kosong."); return; }
      copyText(text, "Log tersalin (aman)!");
    }
    async function loadAll() {
      const res = await fetch("/api/summary");
      STATE = await res.json();
      document.getElementById("output-path").textContent = STATE.paths.output || "";
      document.getElementById("vault-path").textContent = STATE.paths.vault || "";
      document.getElementById("logs-path").textContent = STATE.paths.logs || "";
      document.getElementById("habits-view").textContent = STATE.habits_md || "Belum ada data kebiasaan.";
      document.getElementById("lessons-view").textContent = STATE.lessons_md || "Belum ada pelajaran otomatis.";
      renderFiles();
      renderNotes();
      renderLogs();
    }
    loadAll();
  </script>
</body>
</html>
"""


def _collect_notes(vault_dir: Path, limit: int = 120) -> list[dict[str, Any]]:
    if not vault_dir.is_dir():
        return []
    root = vault_dir.resolve()
    items: list[tuple[float, dict[str, Any]]] = []
    for md in root.rglob("*.md"):
        rel = str(md.relative_to(root)).replace("\\", "/")
        if rel.startswith(".") or "/." in rel:
            continue
        try:
            st = md.stat()
            text = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        meta, body = _parse_frontmatter(text)
        items.append(
            (
                st.st_mtime,
                {
                    "path": rel,
                    "title": meta.get("title") or md.stem,
                    "updated": meta.get("updated") or meta.get("date") or "",
                    "tags": meta.get("tags") or "",
                    "snippet": body[:180].replace("\n", " "),
                },
            )
        )
    items.sort(key=lambda pair: pair[0], reverse=True)
    return [pair[1] for pair in items[:limit]]


def _collect_logs(log_dir: Path, limit: int = 200) -> list[dict[str, Any]]:
    path = log_dir / "tool_calls.jsonl"
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    out: list[dict[str, Any]] = []
    for raw in reversed(lines):
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        if isinstance(obj, dict):
            obj["summary"] = redact_secrets(str(obj.get("summary") or ""))
            obj["error"] = redact_secrets(str(obj.get("error") or ""))
            out.append(obj)
    return out


def _safe_resolve_under(base_dir: Path, rel_path: str) -> Path:
    root = base_dir.resolve()
    cleaned = (rel_path or "").replace("\\", "/").lstrip("/")
    if not cleaned:
        return root
    if cleaned.startswith(".") or "/." in cleaned:
        raise ValueError("Akses folder tersembunyi ditolak.")
    candidate = (root / cleaned).resolve()
    candidate.relative_to(root)
    return candidate


def _read_optional_md(path: Path) -> str:
    if not path.is_file():
        return ""
    return redact_secrets(path.read_text(encoding="utf-8", errors="replace")[:12000])


def create_dashboard_server(
    config: dict[str, Any] | None = None,
    *,
    port: int = 0,
) -> ThreadingHTTPServer:
    paths = ensure_user_hub(config)

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _host_allowed(self) -> bool:
            host = (self.headers.get("Host") or "").split(":", 1)[0].lower()
            return host in ("127.0.0.1", "localhost", "")

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_allowed():
                self._send_json({"status": "error", "message": "Forbidden host"}, status=403)
                return
            parsed = urlsplit(self.path)
            if parsed.path == "/":
                raw = _DASHBOARD_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/summary":
                self._send_json(
                    {
                        "status": "success",
                        "paths": {k: str(v) for k, v in paths.items()},
                        "files": scan_output_files(paths["output"]),
                        "notes": _collect_notes(paths["vault"]),
                        "logs": _collect_logs(paths["logs"]),
                        "habits_md": _read_optional_md(paths["vault"] / "profile" / "HABITS.md"),
                        "lessons_md": _read_optional_md(paths["vault"] / "lessons" / "AUTO_LESSONS.md"),
                    }
                )
                return

            if parsed.path == "/api/note":
                qs = parse_qs(parsed.query)
                rel = (qs.get("path") or [""])[0]
                try:
                    target = _safe_resolve_under(paths["vault"], rel)
                    if not target.is_file() or target.suffix.lower() != ".md":
                        self._send_json({"status": "error", "message": "Catatan tidak ditemukan."}, status=404)
                        return
                    text = redact_secrets(target.read_text(encoding="utf-8", errors="replace")[:24000])
                    self._send_json({"status": "success", "path": rel, "content": text})
                except ValueError:
                    self._send_json({"status": "error", "message": "Path catatan tidak valid."}, status=400)
                return

            self._send_json({"status": "error", "message": "Not found"}, status=404)

        def do_POST(self) -> None:  # noqa: N802
            if not self._host_allowed():
                self._send_json({"status": "error", "message": "Forbidden host"}, status=403)
                return
            parsed = urlsplit(self.path)
            if parsed.path != "/api/open":
                self._send_json({"status": "error", "message": "Not found"}, status=404)
                return
            length = min(int(self.headers.get("Content-Length") or 0), 8192)
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(body.decode("utf-8", errors="replace"))
            except Exception:
                self._send_json({"status": "error", "message": "JSON tidak valid."}, status=400)
                return
            kind = str(data.get("kind") or "home").strip().lower()
            if kind not in paths:
                self._send_json({"status": "error", "message": "Folder tidak dikenali."}, status=400)
                return
            rel = str(data.get("rel_path") or "")
            select = bool(data.get("select", False))
            try:
                target = _safe_resolve_under(paths[kind], rel)
            except ValueError:
                self._send_json({"status": "error", "message": "Path tidak diizinkan."}, status=400)
                return
            if not target.exists():
                self._send_json({"status": "error", "message": "File atau folder tidak ditemukan."}, status=404)
                return
            ok = open_in_file_manager(target, select_file=select)
            self._send_json({"status": "success" if ok else "error", "path": str(target)})

    try:
        server = ThreadingHTTPServer(("127.0.0.1", int(port or 0)), _Handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    return server


def run_dashboard_blocking(
    config: dict[str, Any] | None = None,
    *,
    port: int = 8765,
    open_browser: bool = True,
) -> int:
    server = create_dashboard_server(config, port=port)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    paths = ensure_user_hub(config)
    print(f"XiaoDesk Dashboard aktif di: {url}")
    print(f"Rumah Data : {paths['home']}")
    print(f"Output     : {paths['output']}")
    print(f"Riwayat    : {paths['vault']}")
    print(f"Log        : {paths['logs']}")
    print("Tekan Ctrl+C untuk menutup dashboard.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


class DashboardHandle:
    """Daemon thread wrapper so GUI can open the local dashboard once and stop cleanly on close."""

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url: str = ""

    def ensure_started(self) -> str:
        if self._server is not None and self._thread is not None and self._thread.is_alive():
            return self.url
        self._server = create_dashboard_server(self._config, port=0)
        port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{port}/"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            daemon=True,
            name="xiaovox-web-dashboard",
        )
        self._thread.start()
        return self.url

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
            self._thread = None
