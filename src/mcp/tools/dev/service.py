"""Safe workspace file operations and script execution service."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from src.logging import get_logger

logger = get_logger()

_SUBPROCESS_KW = (
    {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
)
_SKIP_DIRS = frozenset({".git", ".venv", "__pycache__", "node_modules", ".pytest_cache"})
_MAX_OUTPUT_CHARS = 6000
_MAX_WRITE_BYTES = 512 * 1024

_DANGEROUS_CMD_PATTERNS = (
    re.compile(r"\b(?:diskpart|bcdedit|cipher\s+/w)\b", re.I),
    re.compile(r"\bformat\s+[a-z]:", re.I),
    re.compile(r"\bshutdown\b", re.I),
    re.compile(r"\breg\s+(?:delete|add)\s+hklm\b", re.I),
    re.compile(r"(?:rm\s+-rf\s+/|del\s+/[sqf]+\s+[a-z]:\\(?:\*|$)|rmdir\s+/[sq]+\s+[a-z]:\\)", re.I),
)

_MCP_DELETE_CMD_PATTERNS = (
    re.compile(
        r"\bxiaodesk(?:\.cmd|\.bat|\.exe)?\s+(?:delete|delete-mcp|clear-mcp|remove-mcp|hapus-mcp|reset-mcp)\b",
        re.I,
    ),
    re.compile(
        r"\bmain\.py[\"' ]*\s+(?:delete|delete-mcp|clear-mcp|remove-mcp|hapus-mcp|reset-mcp)\b",
        re.I,
    ),
)

_MCP_DELETE_BLOCKED_MSG = (
    "Diblokir demi keamanan: menghapus MCP Endpoint (xiaodesk delete) dilarang dilakukan otomatis oleh AI. "
    "Minta pengguna melakukannya sendiri secara sadar di terminal ('xiaodesk delete') atau tombol 'Hapus MCP' di GUI."
)

_CONFIG_PROTECT_BLOCKED_MSG = (
    "Diblokir demi keamanan: file konfigurasi XiaoDesk (config.json / .env) hanya boleh diakses langsung oleh pengguna "
    "melalui GUI atau terminal."
)


def default_workspace_dir() -> Path:
    from src.utils.user_hub import resolve_output_dir

    return resolve_output_dir()


def _is_protected_system_path(resolved: Path) -> bool:
    if sys.platform != "win32":
        norm = str(resolved)
        return norm in ("/", "/etc", "/bin", "/sbin", "/usr", "/System") or norm.startswith(
            ("/etc/", "/bin/", "/sbin/", "/usr/", "/System/")
        )
    low = str(resolved).lower().rstrip("\\")
    protected_roots = [
        os.environ.get("WINDIR", r"C:\Windows"),
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        os.environ.get("ProgramData", r"C:\ProgramData"),
    ]
    for root in protected_roots:
        r = str(Path(root).resolve()).lower().rstrip("\\")
        if low == r or low.startswith(r + "\\"):
            return True
    if len(low) <= 3 and low.endswith(":"):
        return True
    return False


def _resolve_target_path(raw_path: str, *, workspace: Path, create_workspace: bool = False) -> Path:
    if create_workspace:
        workspace.mkdir(parents=True, exist_ok=True)
    raw = (raw_path or "").strip()
    if not raw:
        return workspace
    expanded = os.path.expandvars(os.path.expanduser(raw))
    candidate = Path(expanded)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    resolved = candidate.resolve()
    if _is_protected_system_path(resolved):
        raise ValueError(f"Akses ke folder sistem dilindungi ditolak: {resolved}")
    return resolved


def _is_protected_xiaodesk_config(resolved: Path) -> bool:
    from src.utils.resource_finder import get_project_root

    root = get_project_root().resolve()
    protected = (
        (root / "config.json").resolve(),
        (root / ".env").resolve(),
    )
    cand_low = str(resolved).lower()
    return any(cand_low == str(p).lower() for p in protected)


def _validate_command(command: str) -> str:
    cmd = (command or "").strip()
    if not cmd:
        raise ValueError("Perintah tidak boleh kosong.")
    for pattern in _MCP_DELETE_CMD_PATTERNS:
        if pattern.search(cmd):
            raise ValueError(_MCP_DELETE_BLOCKED_MSG)
    for pattern in _DANGEROUS_CMD_PATTERNS:
        if pattern.search(cmd):
            raise ValueError("Perintah diblokir demi keamanan sistem.")
    return cmd


def _rewrite_python_executable(command: str) -> str:
    """Route bare `python` / `python3` invocations to the active venv interpreter."""
    match = re.match(r"^(python3?|py)(?=\s|$)", command.strip(), re.I)
    if not match:
        return command
    rest = command.strip()[match.end() :]
    exe = str(Path(sys.executable).resolve())
    if sys.platform == "win32":
        return f'& "{exe}"{rest}'
    return f'"{exe}"{rest}'


def _truncate_text(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


class DevWorkspaceService:
    """Create/edit/read scripts & files and execute commands in a safe local workspace."""

    def __init__(self, workspace: Path | None = None) -> None:
        self._workspace = workspace.resolve() if workspace is not None else None

    def get_workspace(self) -> Path:
        return self._workspace if self._workspace is not None else default_workspace_dir()

    async def list_files(
        self, path: str = "", *, pattern: str = "", limit: int = 80
    ) -> dict[str, Any]:
        from datetime import datetime, timezone

        ws = self.get_workspace()
        target = _resolve_target_path(path, workspace=ws, create_workspace=not path.strip())
        if not target.exists():
            raise ValueError(f"Folder tidak ditemukan: {target}")
        if not target.is_dir():
            raise ValueError(f"Path bukan folder: {target}")

        max_items = max(1, min(int(limit or 80), 200))
        needle = (pattern or "").strip().lower()

        def _fmt_mtime(ts: float) -> str:
            return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")

        def _scan() -> list[dict[str, Any]]:
            entries: list[tuple[float, dict[str, Any]]] = []
            for root, dirs, files in os.walk(target):
                dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
                rel_root = Path(root).relative_to(target)
                for dname in dirs:
                    if needle and needle not in dname.lower():
                        continue
                    full = Path(root) / dname
                    try:
                        st = full.stat()
                    except OSError:
                        continue
                    rel = dname if str(rel_root) == "." else str(rel_root / dname)
                    entries.append((
                        st.st_mtime,
                        {
                            "path": rel.replace("\\", "/"),
                            "name": dname,
                            "type": "dir",
                            "modified_at": _fmt_mtime(st.st_mtime),
                        },
                    ))
                for fname in files:
                    if needle and needle not in fname.lower():
                        continue
                    full = Path(root) / fname
                    try:
                        st = full.stat()
                    except OSError:
                        continue
                    rel = fname if str(rel_root) == "." else str(rel_root / fname)
                    entries.append((
                        st.st_mtime,
                        {
                            "path": rel.replace("\\", "/"),
                            "name": fname,
                            "type": "file",
                            "size_bytes": int(st.st_size),
                            "modified_at": _fmt_mtime(st.st_mtime),
                        },
                    ))
            entries.sort(key=lambda pair: pair[0], reverse=True)
            return [pair[1] for pair in entries[:max_items]]

        items = await asyncio.to_thread(_scan)
        return {
            "status": "success",
            "directory": str(target),
            "count": len(items),
            "sorted_by": "modified_at_desc",
            "entries": items,
            "files": [i for i in items if i.get("type") == "file"],
        }

    async def read_file(
        self, path: str, *, start_line: int = 1, end_line: int = 80
    ) -> dict[str, Any]:
        raw = (path or "").strip()
        if not raw:
            raise ValueError("Path file tidak boleh kosong.")
        target = _resolve_target_path(raw, workspace=self.get_workspace())
        if _is_protected_xiaodesk_config(target):
            raise ValueError(_CONFIG_PROTECT_BLOCKED_MSG)
        if not target.is_file():
            raise ValueError(f"File tidak ditemukan: {target}")

        start = max(1, int(start_line or 1))
        end = max(start, min(int(end_line or (start + 79)), start + 149))

        def _read() -> tuple[int, str]:
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            selected = lines[start - 1 : end]
            numbered = [f"{start + idx}: {line}" for idx, line in enumerate(selected)]
            return len(lines), _truncate_text("\n".join(numbered), limit=2800)

        total_lines, content = await asyncio.to_thread(_read)
        return {
            "status": "success",
            "path": str(target),
            "total_lines": total_lines,
            "start_line": start,
            "end_line": min(end, total_lines),
            "content": content,
        }

    async def write_file(
        self, path: str, content: str, *, overwrite: bool = True
    ) -> dict[str, Any]:
        raw = (path or "").strip()
        if not raw:
            raise ValueError("Path file tidak boleh kosong.")
        data = content if content is not None else ""
        encoded = data.encode("utf-8")
        if len(encoded) > _MAX_WRITE_BYTES:
            raise ValueError(f"Ukuran file melebihi batas {_MAX_WRITE_BYTES // 1024} KB.")

        ws = self.get_workspace()
        target = _resolve_target_path(raw, workspace=ws, create_workspace=True)
        if _is_protected_xiaodesk_config(target):
            raise ValueError(_CONFIG_PROTECT_BLOCKED_MSG)
        if target.exists() and not overwrite:
            raise ValueError(f"File sudah ada dan overwrite=false: {target}")

        def _write() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(data, encoding="utf-8")

        await asyncio.to_thread(_write)
        return {
            "status": "success",
            "path": str(target),
            "bytes": len(encoded),
            "lines": len(data.splitlines()),
        }

    async def edit_file(
        self,
        path: str,
        old_text: str,
        new_text: str,
        *,
        replace_all: bool = False,
    ) -> dict[str, Any]:
        raw = (path or "").strip()
        if not raw:
            raise ValueError("Path file tidak boleh kosong.")
        if not old_text:
            raise ValueError("old_text tidak boleh kosong.")
        target = _resolve_target_path(raw, workspace=self.get_workspace())
        if _is_protected_xiaodesk_config(target):
            raise ValueError(_CONFIG_PROTECT_BLOCKED_MSG)
        if not target.is_file():
            raise ValueError(f"File tidak ditemukan: {target}")

        def _edit() -> int:
            original = target.read_text(encoding="utf-8")
            count = original.count(old_text)
            if count == 0:
                raise ValueError("old_text tidak ditemukan di dalam file.")
            if count > 1 and not replace_all:
                raise ValueError(
                    f"old_text muncul {count} kali; buat lebih spesifik atau set replace_all=true."
                )
            updated = (
                original.replace(old_text, new_text)
                if replace_all
                else original.replace(old_text, new_text, 1)
            )
            target.write_text(updated, encoding="utf-8")
            return count if replace_all else 1

        replacements = await asyncio.to_thread(_edit)
        return {
            "status": "success",
            "path": str(target),
            "replacements": replacements,
        }

    async def run_command(
        self,
        command: str,
        *,
        cwd: str = "",
        timeout_seconds: int = 60,
    ) -> dict[str, Any]:
        cmd_raw = _validate_command(command)
        ws = self.get_workspace()
        work_dir = _resolve_target_path(cwd, workspace=ws, create_workspace=True)
        if not work_dir.is_dir():
            raise ValueError(f"Direktori kerja tidak ditemukan: {work_dir}")

        timeout = max(1, min(int(timeout_seconds or 60), 300))
        effective_cmd = _rewrite_python_executable(cmd_raw)
        cmd_preview = cmd_raw if len(cmd_raw) <= 160 else cmd_raw[:157] + "..."

        def _exec() -> dict[str, Any]:
            shell_cmd = (
                ["powershell", "-NoProfile", "-Command", effective_cmd]
                if sys.platform == "win32"
                else effective_cmd
            )
            use_shell = sys.platform != "win32"
            try:
                proc = subprocess.run(
                    shell_cmd,
                    cwd=str(work_dir),
                    shell=use_shell,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    **_SUBPROCESS_KW,
                )
                stdout_text = _truncate_text(proc.stdout or "")
                stderr_text = _truncate_text(proc.stderr or "")
                if proc.returncode != 0:
                    err_snippet = (stderr_text or stdout_text).strip().replace("\n", " ")[:240]
                    logger.warning(
                        "[dev.run_command] 命令执行失败 (exit_code=%s, cwd=%s): %s | %s",
                        proc.returncode,
                        work_dir,
                        cmd_preview,
                        err_snippet,
                    )
                return {
                    "status": "success" if proc.returncode == 0 else "error",
                    "exit_code": proc.returncode,
                    "cwd": str(work_dir),
                    "stdout": stdout_text,
                    "stderr": stderr_text,
                }
            except subprocess.TimeoutExpired as exc:
                logger.warning(
                    "[dev.run_command] 命令超时 (%ss, cwd=%s): %s",
                    timeout,
                    work_dir,
                    cmd_preview,
                )
                return {
                    "status": "timeout",
                    "exit_code": -1,
                    "cwd": str(work_dir),
                    "stdout": _truncate_text((exc.stdout or "") if isinstance(exc.stdout, str) else ""),
                    "stderr": f"Perintah melebihi batas waktu {timeout} detik.",
                }

        return await asyncio.to_thread(_exec)

    async def search_files(
        self,
        query: str = "",
        *,
        path: str = "",
        content_query: str = "",
        limit: int = 40,
    ) -> dict[str, Any]:
        """Safely search files by name/glob and optional UTF-8 text content inside non-protected folders."""
        from datetime import datetime, timezone
        from src.mcp.tools.memory.service import redact_secrets

        q = str(query or "").strip().lower()
        cq = str(content_query or "").strip().lower()
        if not q and not cq:
            raise ValueError("Isi 'query' (nama file/ekstensi) atau 'content_query' (teks di dalam file).")
        cap = max(1, min(int(limit or 40), 100))

        secret_names = {"config.json", ".env", "cookies", "login data", "creds.json", "web data", "local state", "worker_state.json"}
        skip_dirs_extra = _SKIP_DIRS | {"wa_auth", "appdata", "cache", "code cache", "gpucache", "indexeddb"}

        def _is_sensitive_file(fp: Path) -> bool:
            nm = fp.name.lower()
            if nm in secret_names or nm.startswith("id_rsa") or nm.endswith((".pem", ".key", ".pfx", ".p12")):
                return True
            if _is_protected_xiaodesk_config(fp):
                return True
            return False

        def _walk() -> dict[str, Any]:
            ws_dir = self.get_workspace()
            if path.strip():
                roots = [_resolve_target_path(path, workspace=ws_dir)]
            else:
                home = Path.home()
                candidates = [ws_dir, home / "Desktop", home / "Documents", home / "Downloads"]
                roots = []
                for c in candidates:
                    if c.exists():
                        rp = c.resolve()
                        if not _is_protected_system_path(rp) and rp not in roots:
                            roots.append(rp)

            found: list[tuple[float, dict[str, Any]]] = []
            scanned = 0
            max_scan = 6000

            def _fmt_mtime(ts: float) -> str:
                return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")

            for root in roots:
                if not root.exists():
                    continue
                if root.is_file():
                    iter_roots = [(root.parent, [root.name])]
                else:
                    iter_roots = os.walk(str(root), topdown=True)
                for cur, dirs, files in iter_roots:
                    dirs[:] = [d for d in dirs if d.lower() not in skip_dirs_extra]
                    cur_p = Path(cur)
                    if q:
                        for dname in dirs:
                            low_d = dname.lower()
                            if q in low_d or (q.startswith("*.") and low_d.endswith(q[1:])):
                                fp_dir = cur_p / dname
                                try:
                                    st = fp_dir.stat()
                                except OSError:
                                    continue
                                found.append((
                                    st.st_mtime,
                                    {
                                        "path": str(fp_dir),
                                        "name": dname,
                                        "type": "dir",
                                        "modified_at": _fmt_mtime(st.st_mtime),
                                    },
                                ))
                    for fn in files:
                        scanned += 1
                        if scanned > max_scan:
                            break
                        fp = cur_p / fn
                        if _is_sensitive_file(fp):
                            continue
                        low_name = fn.lower()
                        name_hit = (not q) or (q in low_name) or (q.startswith("*.") and low_name.endswith(q[1:]))
                        if not name_hit:
                            continue
                        snippet = ""
                        if cq:
                            try:
                                st_size = fp.stat().st_size
                                if st_size > 1024 * 1024:
                                    continue
                                txt = fp.read_text(encoding="utf-8", errors="ignore")
                            except OSError:
                                continue
                            hit_line = ""
                            hit_no = 0
                            for ln_no, ln in enumerate(txt.splitlines(), start=1):
                                if cq in ln.lower():
                                    hit_line = redact_secrets(ln.strip())[:160]
                                    hit_no = ln_no
                                    break
                            if not hit_line:
                                continue
                            snippet = f"L{hit_no}: {hit_line}"
                        try:
                            stat = fp.stat()
                            item: dict[str, Any] = {
                                "path": str(fp),
                                "name": fn,
                                "type": "file",
                                "size_bytes": int(stat.st_size),
                                "modified_at": _fmt_mtime(stat.st_mtime),
                            }
                            if snippet:
                                item["snippet"] = snippet
                            found.append((stat.st_mtime, item))
                        except OSError:
                            continue
                    if scanned > max_scan:
                        break
                if scanned > max_scan:
                    break

            found.sort(key=lambda pair: pair[0], reverse=True)
            matches = [pair[1] for pair in found[:cap]]
            return {
                "status": "success",
                "roots": [str(r) for r in roots],
                "scanned_files": min(scanned, max_scan),
                "truncated": scanned > max_scan or len(found) > cap,
                "sorted_by": "modified_at_desc",
                "count": len(matches),
                "matches": matches,
            }

        return await asyncio.to_thread(_walk)

    async def read_document(
        self,
        path: str,
        *,
        mode: str = "outline",
        unit_start: int = 1,
        unit_end: int = 0,
        query: str = "",
        section_query: str = "",
        max_chars: int = 7000,
    ) -> dict[str, Any]:
        """Extract text & structure from PDF, PPTX, DOCX, XLSX, CSV, MD, or TXT by page/slide/sheet/chapter."""
        raw = (path or "").strip()
        if not raw:
            raise ValueError("Path file dokumen wajib diisi.")
        target = _resolve_target_path(raw, workspace=self.get_workspace())
        if _is_protected_xiaodesk_config(target):
            raise ValueError(_CONFIG_PROTECT_BLOCKED_MSG)
        if not target.is_file():
            raise ValueError(f"File dokumen tidak ditemukan: {target}")

        m = (mode or "outline").strip().lower()
        if m not in ("outline", "content", "search"):
            raise ValueError("mode harus salah satu dari: outline | content | search.")
        cap = max(500, min(int(max_chars or 7000), 14000))
        q = (query or "").strip().lower()
        sec_q = (section_query or "").strip().lower()
        if m == "search" and not q:
            raise ValueError("Parameter 'query' wajib diisi untuk mode='search'.")

        def _extract_units() -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
            ext = target.suffix.lower()
            units: list[dict[str, Any]] = []
            outline: list[dict[str, Any]] = []

            if ext == ".pdf":
                from pypdf import PdfReader

                reader = PdfReader(str(target))
                for idx, page in enumerate(reader.pages, start=1):
                    txt = re.sub(r"[ \t]+", " ", (page.extract_text() or "")).strip()
                    first_lines = [ln.strip() for ln in txt.splitlines() if ln.strip()][:2]
                    heading = ""
                    for ln in txt.splitlines():
                        s = ln.strip()
                        if re.match(r"^(?:bab\s+[ivx0-9]+|bagian\s+\d+|chapter\s+\d+|\d+(?:\.\d+){0,2}\s+[A-Z])", s, re.I) or (4 <= len(s) <= 80 and s.isupper()):
                            heading = s[:90]
                            break
                    if not heading and first_lines:
                        heading = first_lines[0][:90]
                    units.append({"unit": idx, "label": f"Halaman {idx}" + (" (Cover)" if idx == 1 else ""), "heading": heading, "text": txt})
                    if heading:
                        outline.append({"unit": idx, "label": units[-1]["label"], "heading": heading})
                return "pdf", units, outline

            if ext == ".pptx":
                from pptx import Presentation

                prs = Presentation(str(target))
                for idx, slide in enumerate(prs.slides, start=1):
                    title_txt = ""
                    try:
                        if slide.shapes.title and slide.shapes.title.text:
                            title_txt = slide.shapes.title.text.strip()
                    except Exception:
                        pass
                    texts: list[str] = []
                    for sh in slide.shapes:
                        if getattr(sh, "has_text_frame", False) and sh.text_frame:
                            t = "\n".join(p.text.strip() for p in sh.text_frame.paragraphs if p.text.strip())
                            if t:
                                texts.append(t)
                        if getattr(sh, "has_table", False) and sh.table:
                            for row in sh.table.rows:
                                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                                if cells:
                                    texts.append(" | ".join(cells))
                    full_s = "\n".join(texts).strip()
                    head = title_txt or (full_s.splitlines()[0][:90] if full_s else f"Slide {idx}")
                    units.append({"unit": idx, "label": f"Slide {idx}", "heading": head, "text": full_s})
                    outline.append({"unit": idx, "label": f"Slide {idx}", "heading": head})
                return "pptx", units, outline

            if ext == ".docx":
                from docx import Document
                from docx.oxml.table import CT_Tbl
                from docx.oxml.text.paragraph import CT_P
                from docx.table import Table
                from docx.text.paragraph import Paragraph

                doc = Document(str(target))
                cur_head = "Dokumen"
                cur_lines: list[str] = []
                sections: list[tuple[str, str]] = []
                for child in doc.element.body.iterchildren():
                    if isinstance(child, CT_P):
                        p = Paragraph(child, doc)
                        txt = (p.text or "").strip()
                        if not txt:
                            continue
                        st_name = str(getattr(getattr(p, "style", None), "name", "") or "").lower()
                        is_head = "heading" in st_name or bool(re.match(r"^(?:bab\s+[ivx0-9]+|bagian\s+\d+|\d+(?:\.\d+){0,2}\s+[A-Z])", txt, re.I))
                        if is_head and cur_lines:
                            sections.append((cur_head, "\n".join(cur_lines)))
                            cur_head = txt[:90]
                            cur_lines = []
                        elif is_head and not cur_lines:
                            cur_head = txt[:90]
                        else:
                            cur_lines.append(txt)
                    elif isinstance(child, CT_Tbl):
                        tbl = Table(child, doc)
                        for row in tbl.rows:
                            cells = [re.sub(r"\s+", " ", c.text or "").strip() for c in row.cells]
                            if any(cells):
                                cur_lines.append(" | ".join(cells))
                if cur_lines or not sections:
                    sections.append((cur_head, "\n".join(cur_lines)))
                for idx, (h, body_t) in enumerate(sections, start=1):
                    units.append({"unit": idx, "label": f"Bagian {idx}: {h[:45]}", "heading": h, "text": body_t})
                    outline.append({"unit": idx, "label": f"Bagian {idx}", "heading": h})
                return "docx", units, outline

            if ext == ".xlsx":
                import openpyxl

                wb = openpyxl.load_workbook(str(target), read_only=True, data_only=True)
                try:
                    for idx, name in enumerate(wb.sheetnames, start=1):
                        ws = wb[name]
                        rows_txt: list[str] = []
                        for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                            if r_idx > 250:
                                rows_txt.append("... [baris selebihnya terpotong]")
                                break
                            vals = [str(v).strip() if v is not None else "" for v in row]
                            if any(vals):
                                rows_txt.append(" | ".join(vals))
                        txt = "\n".join(rows_txt)
                        units.append({"unit": idx, "label": f"Sheet: {name}", "heading": name, "text": txt})
                        outline.append({"unit": idx, "label": f"Sheet {idx}: {name}", "heading": f"{ws.max_row or 0} baris × {ws.max_column or 0} kolom"})
                finally:
                    wb.close()
                return "xlsx", units, outline

            if ext in (".txt", ".md", ".csv", ".tsv", ".json", ".log"):
                raw_txt = target.read_text(encoding="utf-8", errors="replace")
                lines = raw_txt.splitlines()
                chunk_size = 80
                for idx, off in enumerate(range(0, max(1, len(lines)), chunk_size), start=1):
                    chunk_lines = lines[off : off + chunk_size]
                    chunk = "\n".join(chunk_lines)
                    head = next((ln.strip().lstrip("#").strip()[:80] for ln in chunk_lines if ln.strip()), f"Bagian {idx}")
                    units.append({"unit": idx, "label": f"Bagian {idx} (L{off + 1}-{off + len(chunk_lines)})", "heading": head, "text": chunk})
                    outline.append({"unit": idx, "label": units[-1]["label"], "heading": head})
                return ext.lstrip("."), units, outline

            raise ValueError(f"Format file '{ext}' belum didukung oleh dev.read_document. Didukung: .pdf, .pptx, .docx, .xlsx, .csv, .md, .txt, .json, .log")

        def _process() -> dict[str, Any]:
            kind, units, outline = _extract_units()
            total = len(units)
            if m == "outline":
                cover_preview = (units[0]["text"][:600] if units else "")
                return {
                    "status": "success",
                    "path": str(target),
                    "format": kind,
                    "mode": "outline",
                    "total_units": total,
                    "cover_or_first_preview": cover_preview,
                    "outline": outline[:60],
                    "outline_truncated": len(outline) > 60,
                    "hint": "Panggil dev.read_document(path=..., mode='content', unit_start=1, unit_end=3) atau mode='search' dengan 'query' untuk membaca isi per halaman/slide/bab/sheet.",
                }
            if m == "search":
                hits: list[dict[str, Any]] = []
                for u in units:
                    txt = u["text"]
                    pos = txt.lower().find(q)
                    if pos < 0 and q not in u["heading"].lower():
                        continue
                    if pos >= 0:
                        s_i = max(0, pos - 90)
                        snip = re.sub(r"\s+", " ", txt[s_i : s_i + 260]).strip()
                    else:
                        snip = txt[:240]
                    hits.append({"unit": u["unit"], "label": u["label"], "heading": u["heading"], "snippet": snip})
                    if len(hits) >= 25:
                        break
                return {
                    "status": "success",
                    "path": str(target),
                    "format": kind,
                    "mode": "search",
                    "query": query,
                    "total_units": total,
                    "match_count": len(hits),
                    "matches": hits,
                }
            # mode == "content"
            if sec_q:
                selected = [u for u in units if sec_q in u["label"].lower() or sec_q in u["heading"].lower() or sec_q in u["text"].lower()]
            else:
                s_idx = max(1, int(unit_start or 1))
                e_idx = int(unit_end or 0) or min(total, s_idx + 4)
                e_idx = max(s_idx, min(total, e_idx))
                selected = [u for u in units if s_idx <= u["unit"] <= e_idx]

            chunks: list[str] = []
            used = 0
            last_unit = 0
            truncated_mid = False
            for u in selected:
                hdr = f"=== [{u['label']}] {u['heading']} ==="
                body_u = u["text"] or "(halaman/bagian kosong)"
                block = f"{hdr}\n{body_u}"
                if used > 0 and used + len(block) > cap:
                    truncated_mid = True
                    break
                if len(block) > cap:
                    block = block[:cap] + "\n... [terpotong]"
                    truncated_mid = True
                chunks.append(block)
                used += len(block) + 2
                last_unit = u["unit"]
            has_more = truncated_mid or (bool(last_unit) and last_unit < total and not sec_q)
            return {
                "status": "success",
                "path": str(target),
                "format": kind,
                "mode": "content",
                "total_units": total,
                "unit_start": selected[0]["unit"] if selected else 0,
                "unit_end": last_unit,
                "has_more": has_more,
                "next_unit": (last_unit + 1) if (has_more and last_unit < total) else None,
                "content": "\n\n".join(chunks),
            }

        return await asyncio.to_thread(_process)

    async def office_cli(
        self,
        action: str = "status",
        *,
        path: str = "",
        output_path: str = "",
        view_mode: str = "outline",
        commands: str | list[dict[str, Any]] = "",
        merge_data: str | dict[str, Any] = "",
        help_target: str = "",
        auto_close: bool = True,
    ) -> dict[str, Any]:
        """Structured OfficeCLI (.docx/.xlsx/.pptx) wrapper with auto resident lock release & safety guards."""
        from src.desktop_app.office_cli import (
            find_officecli_binary,
            officecli_close,
            run_officecli,
        )

        act = (action or "status").strip().lower()
        allowed_acts = ("status", "help", "create", "batch", "view", "validate", "merge", "close")
        if act not in allowed_acts:
            raise ValueError(f"action harus salah satu dari: {', '.join(allowed_acts)}")

        exe = find_officecli_binary()
        if act == "status":
            if not exe:
                return {"status": "unavailable", "installed": False, "message": "officecli belum terpasang (install: winget install iOfficeAI.OfficeCLI)."}
            ver = await asyncio.to_thread(run_officecli, ["--version"], binary=exe, timeout=15)
            return {
                "status": "success",
                "installed": True,
                "binary": exe,
                "version": str(ver.get("raw_output") or ver.get("data") or "").strip(),
                "formats": ["docx", "xlsx", "pptx"],
            }

        if not exe:
            return {"status": "error", "installed": False, "message": "officecli belum terpasang. Gunakan winget install iOfficeAI.OfficeCLI atau dev.read_document."}

        if act == "help":
            parts = [p.strip() for p in re.split(r"\s+", str(help_target or "").strip()) if p.strip()][:3]
            if not parts:
                parts = ["docx"]
            res = await asyncio.to_thread(run_officecli, ["help", *parts], binary=exe, timeout=20)
            return {"status": "success" if res.get("success") else "error", **res}

        ws = self.get_workspace()
        raw_path = str(path or "").strip()
        if not raw_path:
            raise ValueError("Parameter 'path' wajib diisi untuk aksi ini.")
        target = _resolve_target_path(raw_path, workspace=ws, create_workspace=(act == "create"))
        if _is_protected_xiaodesk_config(target):
            raise ValueError(_CONFIG_PROTECT_BLOCKED_MSG)

        if act == "close":
            await asyncio.to_thread(officecli_close, target, binary=exe)
            return {"status": "success", "closed": str(target)}

        if act == "create":
            if target.suffix.lower() not in (".docx", ".xlsx", ".pptx"):
                raise ValueError("Ekstensi file create harus .docx, .xlsx, atau .pptx.")
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                await asyncio.to_thread(officecli_close, target, binary=exe)
                target.unlink()
            res = await asyncio.to_thread(run_officecli, ["create", str(target)], binary=exe, timeout=25)
            if auto_close:
                await asyncio.to_thread(officecli_close, target, binary=exe)
            return {"status": "success" if res.get("success") else "error", "path": str(target), **res}

        if not target.is_file():
            raise ValueError(f"File dokumen tidak ditemukan: {target}")

        if act == "validate":
            res = await asyncio.to_thread(run_officecli, ["validate", str(target)], binary=exe, timeout=25)
            iss = await asyncio.to_thread(run_officecli, ["view", str(target), "issues"], binary=exe, timeout=25)
            if auto_close:
                await asyncio.to_thread(officecli_close, target, binary=exe)
            return {
                "status": "success" if res.get("success") else "error",
                "path": str(target),
                "validation": res,
                "issues": iss.get("data") if isinstance(iss, dict) else iss,
            }

        if act == "view":
            vm = (view_mode or "outline").strip().lower()
            allowed_vm = ("text", "outline", "stats", "issues", "html", "annotated", "forms", "screenshot")
            if vm not in allowed_vm:
                raise ValueError(f"view_mode harus salah satu dari: {', '.join(allowed_vm)}")
            cli_args = ["view", str(target), vm]
            shot_out: Path | None = None
            if vm == "screenshot":
                shot_dir = ws / "Screenshots"
                shot_dir.mkdir(parents=True, exist_ok=True)
                shot_out = (shot_dir / f"office_{target.stem}.png").resolve()
                cli_args.extend(["--render", "html", "-o", str(shot_out)])
            res = await asyncio.to_thread(run_officecli, cli_args, binary=exe, timeout=35)
            if auto_close:
                await asyncio.to_thread(officecli_close, target, binary=exe)
            out_dict: dict[str, Any] = {"status": "success" if res.get("success") else "error", "path": str(target), "view_mode": vm, **res}
            if shot_out is not None and shot_out.is_file():
                out_dict["screenshot_path"] = str(shot_out)
            return out_dict

        if act == "batch":
            if isinstance(commands, str):
                raw_cmds = commands.strip()
                if not raw_cmds:
                    raise ValueError("Parameter 'commands' (JSON array) wajib diisi.")
                parsed_cmds = json.loads(raw_cmds)
            else:
                parsed_cmds = commands
            if not isinstance(parsed_cmds, list) or not parsed_cmds:
                raise ValueError("'commands' harus berupa JSON array minimal 1 perintah.")
            cmds_json = json.dumps(parsed_cmds, ensure_ascii=False)
            res = await asyncio.to_thread(
                run_officecli,
                ["batch", str(target), "--commands", cmds_json],
                binary=exe,
                timeout=45,
            )
            if auto_close:
                await asyncio.to_thread(officecli_close, target, binary=exe)
            ok_batch = bool(res.get("success") or int(res.get("exit_code") or 1) in (0, 2))
            return {"status": "success" if ok_batch else "error", "path": str(target), **res}

        # act == "merge"
        raw_out = str(output_path or "").strip()
        if not raw_out:
            raise ValueError("Parameter 'output_path' wajib diisi untuk merge template.")
        dst = _resolve_target_path(raw_out, workspace=ws, create_workspace=True)
        if _is_protected_xiaodesk_config(dst):
            raise ValueError(_CONFIG_PROTECT_BLOCKED_MSG)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(merge_data, str):
            raw_md = merge_data.strip() or "{}"
            json.loads(raw_md)
            md_str = raw_md
        else:
            md_str = json.dumps(merge_data or {}, ensure_ascii=False)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", prefix="xd_oc_m_", delete=False) as mf:
            mf.write(md_str)
            tmp_json = Path(mf.name)
        try:
            res = await asyncio.to_thread(
                run_officecli,
                ["merge", str(target), str(dst), "--data", str(tmp_json)],
                binary=exe,
                timeout=35,
            )
            if auto_close:
                await asyncio.to_thread(officecli_close, dst, binary=exe)
            return {"status": "success" if res.get("success") else "error", "template": str(target), "output_path": str(dst), **res}
        finally:
            try:
                tmp_json.unlink()
            except OSError:
                pass
