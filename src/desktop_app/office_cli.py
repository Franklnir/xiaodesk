"""Optional OfficeCLI (iOfficeAI/OfficeCLI) bridge for rich .docx, .xlsx, and .pptx creation, editing, and inspection."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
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
_SUPPORTED_FORMATS = frozenset({"docx", "xlsx", "pptx"})
_COL_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _col_name(idx_1: int) -> str:
    """Convert 1-based column index into Excel column letters (1->A, 27->AA)."""
    n = max(1, int(idx_1))
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = _COL_LETTERS[rem] + out
    return out


def find_officecli_binary() -> str | None:
    """Locate officecli.exe across PATH and Windows WinGet install directories."""
    on_path = shutil.which("officecli")
    if on_path:
        return on_path
    if sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        candidates = [
            local_app / "Microsoft" / "WinGet" / "Links" / "officecli.exe",
        ]
        pkg_root = local_app / "Microsoft" / "WinGet" / "Packages"
        if pkg_root.is_dir():
            for pkg in pkg_root.glob("iOfficeAI.OfficeCLI*"):
                candidates.append(pkg / "officecli.exe")
                candidates.append(pkg / "officecli-win-x64.exe")
        for cand in candidates:
            if cand.is_file():
                return str(cand)
    return None


def run_officecli(
    args: list[str],
    *,
    cwd: Path | None = None,
    input_text: str | None = None,
    timeout: int = 45,
    binary: str | None = None,
) -> dict[str, Any]:
    """Run officecli with --json output and return a structured result dict."""
    exe = binary or find_officecli_binary()
    if not exe:
        return {"success": False, "error": "officecli belum terpasang di sistem.", "available": False}
    cmd = [exe, *args]
    if "--json" not in cmd:
        cmd.append("--json")
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(5, int(timeout or 45)),
            **_SUBPROCESS_KW,
        )
    except subprocess.TimeoutExpired:
        return {"success": False, "error": f"officecli timeout ({timeout}s).", "available": True}
    except OSError as exc:
        return {"success": False, "error": str(exc), "available": False}

    raw_out = (proc.stdout or "").strip()
    raw_err = (proc.stderr or "").strip()
    parsed: dict[str, Any] | None = None
    if raw_out:
        try:
            obj = json.loads(raw_out)
            if isinstance(obj, dict):
                parsed = obj
        except json.JSONDecodeError:
            # Handle newline-delimited / trailing JSON object if any preamble was printed
            for candidate in reversed(raw_out.splitlines()):
                s = candidate.strip()
                if s.startswith("{") and s.endswith("}"):
                    try:
                        obj = json.loads(s)
                        if isinstance(obj, dict):
                            parsed = obj
                            break
                    except json.JSONDecodeError:
                        pass
    if parsed is not None:
        parsed.setdefault("exit_code", proc.returncode)
        parsed.setdefault("available", True)
        if "success" not in parsed:
            parsed["success"] = proc.returncode == 0
        return parsed
    return {
        "success": proc.returncode == 0,
        "exit_code": proc.returncode,
        "available": True,
        "raw_output": (raw_out or raw_err)[:4000],
        "error": "" if proc.returncode == 0 else (raw_err or raw_out or f"exit_code={proc.returncode}")[:600],
    }


def officecli_close(path: Path, *, binary: str | None = None) -> None:
    """Flush and release any active OfficeCLI background resident holding path."""
    exe = binary or find_officecli_binary()
    if not exe:
        return
    try:
        run_officecli(["close", str(path)], timeout=15, binary=exe)
    except Exception:
        pass


def _prepare_clean_target(out_path: Path, *, binary: str) -> None:
    if out_path.exists():
        officecli_close(out_path, binary=binary)
        try:
            out_path.unlink()
        except OSError:
            pass
    out_path.parent.mkdir(parents=True, exist_ok=True)


def render_docx_with_officecli(
    out_path: Path,
    *,
    title: str,
    body: str,
    note: str = "",
    ts_str: str = "",
) -> bool:
    """Render a richly formatted Word (.docx) document using OfficeCLI Markdown expansion + styling."""
    exe = find_officecli_binary()
    if not exe:
        return False
    _prepare_clean_target(out_path, binary=exe)
    tmp_md: Path | None = None
    try:
        cr = run_officecli(["create", str(out_path)], binary=exe, timeout=25)
        if not cr.get("success"):
            return False

        md_parts = [f"# {title}"]
        meta_bits = ["XiaoDesk Automation"]
        if ts_str:
            meta_bits.append(ts_str)
        if note:
            meta_bits.append(f"Instruksi: {note}")
        md_parts.append(f"> {' | '.join(meta_bits)}")
        md_parts.append("")
        md_parts.append(body.strip() or "(Tidak ada konten.)")

        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            suffix=".md",
            prefix="xd_oc_",
            delete=False,
        ) as fh:
            fh.write("\n".join(md_parts) + "\n")
            tmp_md = Path(fh.name)

        cmds: list[dict[str, Any]] = [
            {
                "command": "add",
                "parent": "/",
                "type": "header",
                "props": {"type": "default", "text": f"XiaoDesk • {title[:60]}", "align": "right", "size": "9", "color": "#6B7280"},
            },
            {
                "command": "add",
                "parent": "/",
                "type": "footer",
                "props": {"type": "default", "text": "Halaman ", "field": "page", "align": "center", "size": "9", "color": "#6B7280"},
            },
            {
                "command": "add",
                "parent": "/body",
                "type": "markdown",
                "props": {"src": str(tmp_md)},
            },
        ]
        bt = run_officecli(
            ["batch", str(out_path), "--commands", json.dumps(cmds, ensure_ascii=False)],
            binary=exe,
            timeout=45,
        )
        if not bt.get("success") and int(bt.get("exit_code") or 0) == 1:
            return False

        val = run_officecli(["validate", str(out_path)], binary=exe, timeout=25)
        officecli_close(out_path, binary=exe)
        return bool(val.get("success") and out_path.is_file() and out_path.stat().st_size > 0)
    except Exception as exc:
        logger.debug("OfficeCLI docx fallback triggered: %s", exc)
        officecli_close(out_path, binary=exe)
        return False
    finally:
        if tmp_md is not None:
            try:
                tmp_md.unlink()
            except OSError:
                pass


def render_xlsx_with_officecli(
    out_path: Path,
    *,
    title: str,
    rows: list[list[str]],
    note: str = "",
    ts_str: str = "",
) -> bool:
    """Render an Excel (.xlsx) workbook via OfficeCLI with styled headers and auto-evaluated formulas."""
    exe = find_officecli_binary()
    if not exe:
        return False
    _prepare_clean_target(out_path, binary=exe)
    tmp_csv: Path | None = None
    try:
        cr = run_officecli(["create", str(out_path)], binary=exe, timeout=25)
        if not cr.get("success"):
            return False

        safe_rows = rows or [["Isi"], ["(kosong)"]]
        formula_cells: list[tuple[str, str]] = []
        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf)
        for r_idx, row in enumerate(safe_rows, start=1):
            clean_row: list[str] = []
            for c_idx, val in enumerate(row, start=1):
                txt = str(val or "").strip()
                if txt.startswith("=") and len(txt) > 1:
                    formula_cells.append((f"{_col_name(c_idx)}{r_idx}", txt[1:]))
                    clean_row.append("")
                else:
                    clean_row.append(txt)
            writer.writerow(clean_row)

        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="",
            suffix=".csv",
            prefix="xd_oc_",
            delete=False,
        ) as fh:
            fh.write(csv_buf.getvalue())
            tmp_csv = Path(fh.name)

        imp = run_officecli(["import", str(out_path), "/Sheet1", str(tmp_csv)], binary=exe, timeout=30)
        if not imp.get("success"):
            return False

        max_cols = max((len(r) for r in safe_rows), default=1)
        cmds: list[dict[str, Any]] = []
        for c_idx in range(1, max_cols + 1):
            ref = f"/Sheet1/{_col_name(c_idx)}1"
            cmds.append({
                "command": "set",
                "path": ref,
                "props": {"font.bold": "true", "fill": "#7C3AED", "font.color": "#FFFFFF"},
            })
        for cell_ref, formula_body in formula_cells:
            cmds.append({
                "command": "set",
                "path": f"/Sheet1/{cell_ref}",
                "props": {"formula": formula_body},
            })
        if note or title:
            cmds.append({"command": "add", "parent": "/", "type": "sheet", "props": {"name": "Info"}})
            cmds.append({"command": "set", "path": "/Info/A1", "props": {"value": "Judul", "font.bold": "true"}})
            cmds.append({"command": "set", "path": "/Info/B1", "props": {"value": title}})
            if ts_str:
                cmds.append({"command": "set", "path": "/Info/A2", "props": {"value": "Dibuat", "font.bold": "true"}})
                cmds.append({"command": "set", "path": "/Info/B2", "props": {"value": ts_str}})
            if note:
                cmds.append({"command": "set", "path": "/Info/A3", "props": {"value": "Instruksi", "font.bold": "true"}})
                cmds.append({"command": "set", "path": "/Info/B3", "props": {"value": note[:300]}})

        if cmds:
            bt = run_officecli(
                ["batch", str(out_path), "--commands", json.dumps(cmds, ensure_ascii=False)],
                binary=exe,
                timeout=45,
            )
            if not bt.get("success") and int(bt.get("exit_code") or 0) == 1:
                return False

        officecli_close(out_path, binary=exe)
        return out_path.is_file() and out_path.stat().st_size > 0
    except Exception as exc:
        logger.debug("OfficeCLI xlsx fallback triggered: %s", exc)
        officecli_close(out_path, binary=exe)
        return False
    finally:
        if tmp_csv is not None:
            try:
                tmp_csv.unlink()
            except OSError:
                pass


def render_pptx_with_officecli(
    out_path: Path,
    *,
    title: str,
    slides: list[tuple[str, list[str]]],
    note: str = "",
    ts_str: str = "",
) -> bool:
    """Render a PowerPoint (.pptx) presentation via OfficeCLI with styled cards and slide layouts."""
    exe = find_officecli_binary()
    if not exe:
        return False
    _prepare_clean_target(out_path, binary=exe)
    try:
        cr = run_officecli(["create", str(out_path)], binary=exe, timeout=25)
        if not cr.get("success"):
            return False

        cmds: list[dict[str, Any]] = [
            {"command": "add", "parent": "/", "type": "slide", "props": {"layout": "blank"}},
            {
                "command": "add",
                "parent": "/slide[1]",
                "type": "shape",
                "props": {"x": "0cm", "y": "0cm", "width": "33.87cm", "height": "0.5cm", "fill": "#7C3AED", "line": "none"},
            },
            {
                "command": "add",
                "parent": "/slide[1]",
                "type": "shape",
                "props": {
                    "text": title,
                    "x": "2.2cm",
                    "y": "5.2cm",
                    "width": "29.4cm",
                    "height": "3.2cm",
                    "size": "32",
                    "bold": "true",
                    "color": "#1E1B4B",
                    "fill": "none",
                    "line": "none",
                    "align": "center",
                    "valign": "middle",
                },
            },
            {
                "command": "add",
                "parent": "/slide[1]",
                "type": "shape",
                "props": {
                    "text": f"XiaoDesk Automation  |  {ts_str}" + (f"\n{note[:180]}" if note else ""),
                    "x": "3cm",
                    "y": "9.0cm",
                    "width": "27.8cm",
                    "height": "2.2cm",
                    "size": "14",
                    "color": "#64748B",
                    "fill": "none",
                    "line": "none",
                    "align": "center",
                    "valign": "top",
                },
            },
        ]

        for idx, (s_title, bullets) in enumerate(slides[:15], start=2):
            body_text = "\n".join(f"• {b}" for b in bullets) if bullets else "• (Kosong)"
            cmds.extend([
                {"command": "add", "parent": "/", "type": "slide", "props": {"layout": "blank"}},
                {
                    "command": "add",
                    "parent": f"/slide[{idx}]",
                    "type": "shape",
                    "props": {"x": "0cm", "y": "0cm", "width": "33.87cm", "height": "0.35cm", "fill": "#7C3AED", "line": "none"},
                },
                {
                    "command": "add",
                    "parent": f"/slide[{idx}]",
                    "type": "shape",
                    "props": {
                        "text": s_title,
                        "x": "1.8cm",
                        "y": "1.1cm",
                        "width": "30.2cm",
                        "height": "1.8cm",
                        "size": "22",
                        "bold": "true",
                        "color": "#1E1B4B",
                        "fill": "none",
                        "line": "none",
                        "align": "left",
                        "valign": "middle",
                    },
                },
                {
                    "command": "add",
                    "parent": f"/slide[{idx}]",
                    "type": "shape",
                    "props": {
                        "text": body_text,
                        "x": "1.8cm",
                        "y": "3.4cm",
                        "width": "30.2cm",
                        "height": "13.6cm",
                        "size": "16",
                        "color": "#0F172A",
                        "fill": "#F8FAFC",
                        "line": "#E2E8F0:1",
                        "align": "left",
                        "valign": "top",
                    },
                },
            ])

        bt = run_officecli(
            ["batch", str(out_path), "--commands", json.dumps(cmds, ensure_ascii=False)],
            binary=exe,
            timeout=45,
        )
        if not bt.get("success") and int(bt.get("exit_code") or 0) == 1:
            return False

        val = run_officecli(["validate", str(out_path)], binary=exe, timeout=25)
        officecli_close(out_path, binary=exe)
        return bool(val.get("success") and out_path.is_file() and out_path.stat().st_size > 0)
    except Exception as exc:
        logger.debug("OfficeCLI pptx fallback triggered: %s", exc)
        officecli_close(out_path, binary=exe)
        return False


def supported_formats() -> tuple[str, ...]:
    return tuple(sorted(_SUPPORTED_FORMATS))
