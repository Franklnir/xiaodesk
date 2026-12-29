"""Six ultra-lightweight document slash skills: /pdf, /docx, /xlsx, /pptx, /md, /txt."""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.desktop_app.security import sanitize_filename

SUPPORTED_SKILLS = ("/pdf", "/docx", "/xlsx", "/pptx", "/md", "/txt")

_SKILL_SUBDIR = {
    "/pdf": ("PDF", ".pdf", "PDF"),
    "/docx": ("Docs", ".docx", "Docs"),
    "/xlsx": ("Excel", ".xlsx", "Excel"),
    "/pptx": ("Docs", ".pptx", "Docs"),
    "/md": ("Docs", ".md", "Docs"),
    "/txt": ("Docs", ".txt", "Docs"),
}


def _now_stamp() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S")


def _clean_pdf_text(text: str) -> str:
    """Replace characters outside Latin-1 with safe ASCII fallbacks for built-in Helvetica."""
    replacements = {
        "\u2014": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "*",
        "\u2026": "...",
        "\u2192": "->",
        "\u00d7": "x",
        "\u2248": "~",
        "\u2265": ">=",
        "\u2264": "<=",
    }
    out = str(text or "")
    for src, dst in replacements.items():
        out = out.replace(src, dst)
    return out.encode("latin-1", "replace").decode("latin-1")


def _extract_rows_for_excel(content: str) -> list[list[str]]:
    """Parse Markdown tables, CSV/TSV, or plain lines into spreadsheet rows."""
    lines = [ln.rstrip() for ln in (content or "").splitlines() if ln.strip()]
    if not lines:
        return [["Isi"], ["(kosong)"]]
    # Markdown pipe table detection
    pipe_lines = [ln for ln in lines if "|" in ln]
    if len(pipe_lines) >= 2:
        rows: list[list[str]] = []
        for ln in pipe_lines:
            if re.fullmatch(r"[\s|:\-]+", ln):
                continue
            parts = [p.strip() for p in ln.strip().strip("|").split("|")]
            if any(parts):
                rows.append(parts)
        if rows:
            return rows
    # CSV detection
    if "," in lines[0] and len(lines) >= 2 and all(ln.count(",") >= 1 for ln in lines[: min(3, len(lines))]):
        try:
            reader = csv.reader(io.StringIO("\n".join(lines)))
            parsed = [row for row in reader if any(c.strip() for c in row)]
            if parsed:
                return parsed
        except Exception:
            pass
    return [["Baris", "Konten"]] + [[str(i + 1), ln] for i, ln in enumerate(lines)]


def _split_slides(title: str, content: str) -> list[tuple[str, list[str]]]:
    """Turn Markdown headings or plain chunks into concise presentation slides."""
    slides: list[tuple[str, list[str]]] = []
    cur_title = ""
    cur_lines: list[str] = []
    for raw in (content or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if cur_title or cur_lines:
                slides.append((cur_title or title, cur_lines[:8]))
            cur_title = line.lstrip("#").strip()[:80]
            cur_lines = []
        else:
            cur_lines.append(line.lstrip("-*• ").strip()[:180])
            if len(cur_lines) >= 7:
                slides.append((cur_title or f"{title} ({len(slides) + 1})", cur_lines))
                cur_lines = []
    if cur_title or cur_lines:
        slides.append((cur_title or title, cur_lines))
    if not slides:
        slides.append((title, ["(Tidak ada konten teks dari node sebelumnya.)"]))
    return slides[:15]


def generate_document(
    skill: str,
    *,
    content: str,
    output_dir: Path,
    title: str = "Dokumen XiaoDesk",
    filename: str = "",
    prompt_note: str = "",
) -> Path:
    """Create a real document for /pdf, /docx, /xlsx, /pptx, /md, or /txt inside output_dir."""
    norm = (skill or "").strip().lower()
    if not norm.startswith("/"):
        norm = "/" + norm
    if norm not in _SKILL_SUBDIR:
        raise ValueError(f"Skill '{skill}' tidak didukung. Pilih: {', '.join(SUPPORTED_SKILLS)}")

    subdir, ext, _cat = _SKILL_SUBDIR[norm]
    target_dir = Path(output_dir).resolve() / subdir
    target_dir.mkdir(parents=True, exist_ok=True)
    stem_seed = filename.strip() or f"{re.sub(r'[^a-zA-Z0-9]+', '_', title).strip('_').lower()[:36] or 'doc'}_{_now_stamp()}"
    safe_name = sanitize_filename(stem_seed, default_stem=f"doc_{_now_stamp()}", ext=ext)
    out_path = (target_dir / safe_name).resolve()
    out_path.relative_to(target_dir)

    clean_title = (title or "Dokumen XiaoDesk").strip()[:120]
    body = (content or "").strip() or "(Tidak ada teks masukan.)"
    note = (prompt_note or "").strip()
    ts_str = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")

    if norm == "/txt":
        parts = [clean_title, f"Dibuat: {ts_str}"]
        if note:
            parts.append(f"Instruksi: {note}")
        parts.extend(["", body, ""])
        out_path.write_text("\n".join(parts), encoding="utf-8")
        return out_path

    if norm == "/md":
        lines = [f"# {clean_title}", "", f"> Dibuat oleh **XiaoDesk** pada `{ts_str}`"]
        if note:
            lines.append(f"> Instruksi: {note}")
        lines.extend(["", body, ""])
        out_path.write_text("\n".join(lines), encoding="utf-8")
        return out_path

    if norm == "/pdf":
        from fpdf import FPDF

        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=16)
        pdf.set_margins(18, 16, 18)
        pdf.add_page()
        # Header accent bar (OpenBot purple!)
        pdf.set_fill_color(124, 58, 237)
        pdf.rect(0, 0, 210, 6, style="F")
        pdf.set_font("Helvetica", "B", 16)
        pdf.set_text_color(30, 27, 75)
        eff_w = pdf.w - pdf.l_margin - pdf.r_margin
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(eff_w, 9, _clean_pdf_text(clean_title), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "I", 9)
        pdf.set_text_color(100, 116, 139)
        pdf.set_x(pdf.l_margin)
        pdf.cell(eff_w, 6, _clean_pdf_text(f"XiaoDesk Automation  |  {ts_str}"), new_x="LMARGIN", new_y="NEXT")
        if note:
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(75, 85, 99)
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(eff_w, 6, _clean_pdf_text(f"Instruksi: {note}"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)
        pdf.set_draw_color(221, 214, 254)
        pdf.line(18, pdf.get_y(), 192, pdf.get_y())
        pdf.ln(4)
        pdf.set_font("Helvetica", "", 11)
        pdf.set_text_color(15, 23, 42)
        for line in body.splitlines():
            clean_ln = _clean_pdf_text(line)
            pdf.set_x(pdf.l_margin)
            if line.strip().startswith("#"):
                pdf.ln(2)
                pdf.set_font("Helvetica", "B", 12)
                pdf.set_text_color(109, 40, 217)
                pdf.set_x(pdf.l_margin)
                pdf.multi_cell(eff_w, 7, clean_ln.lstrip("#").strip(), new_x="LMARGIN", new_y="NEXT")
                pdf.set_font("Helvetica", "", 11)
                pdf.set_text_color(15, 23, 42)
            elif not clean_ln.strip():
                pdf.ln(3)
            else:
                pdf.multi_cell(eff_w, 6.2, clean_ln, new_x="LMARGIN", new_y="NEXT")
        pdf.output(str(out_path))
        return out_path

    if norm == "/docx":
        from src.desktop_app.office_cli import render_docx_with_officecli

        if render_docx_with_officecli(out_path, title=clean_title, body=body, note=note, ts_str=ts_str):
            return out_path

        from docx import Document
        from docx.shared import Pt, RGBColor

        doc = Document()
        heading = doc.add_heading(clean_title, level=1)
        for run in heading.runs:
            run.font.color.rgb = RGBColor(0x1E, 0x1B, 0x4B)
        meta = doc.add_paragraph()
        mr = meta.add_run(f"XiaoDesk Automation • {ts_str}" + (f" • {note}" if note else ""))
        mr.italic = True
        mr.font.size = Pt(9.5)
        mr.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)
        for raw_ln in body.splitlines():
            stripped = raw_ln.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                h = doc.add_heading(stripped.lstrip("#").strip(), level=2)
                for run in h.runs:
                    run.font.color.rgb = RGBColor(0x6D, 0x28, 0xD9)
            elif stripped.startswith(("- ", "* ", "• ")):
                doc.add_paragraph(stripped[2:].strip(), style="List Bullet")
            else:
                doc.add_paragraph(stripped)
        doc.save(str(out_path))
        return out_path

    if norm == "/xlsx":
        from src.desktop_app.office_cli import render_xlsx_with_officecli

        rows = _extract_rows_for_excel(body)
        if render_xlsx_with_officecli(out_path, title=clean_title, rows=rows, note=note, ts_str=ts_str):
            return out_path

        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Output"
        hdr_fill = PatternFill("solid", fgColor="7C3AED")
        hdr_font = Font(bold=True, color="FFFFFF")
        for r_idx, row in enumerate(rows, start=1):
            ws.append(row)
            if r_idx == 1:
                for c_idx in range(1, len(row) + 1):
                    cell = ws.cell(1, c_idx)
                    cell.fill = hdr_fill
                    cell.font = hdr_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
        # Auto column widths (capped so sheets stay readable)
        for col_cells in ws.columns:
            max_len = max((len(str(c.value or "")) for c in col_cells), default=10)
            ws.column_dimensions[col_cells[0].column_letter].width = min(max(12, max_len + 3), 55)
        if note:
            meta_ws = wb.create_sheet("Info")
            meta_ws.append(["Judul", clean_title])
            meta_ws.append(["Dibuat", ts_str])
            meta_ws.append(["Instruksi", note])
        wb.save(str(out_path))
        return out_path

    if norm == "/pptx":
        from src.desktop_app.office_cli import render_pptx_with_officecli

        slides = _split_slides(clean_title, body)
        if render_pptx_with_officecli(out_path, title=clean_title, slides=slides, note=note, ts_str=ts_str):
            return out_path

        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.util import Inches, Pt

        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)

        # Title slide
        title_slide = prs.slides.add_slide(prs.slide_layouts[0])
        title_slide.shapes.title.text = clean_title
        title_slide.shapes.title.text_frame.paragraphs[0].font.color.rgb = RGBColor(0x1E, 0x1B, 0x4B)
        sub = title_slide.placeholders[1]
        sub.text = f"XiaoDesk Automation • {ts_str}" + (f"\n{note}" if note else "")

        for s_title, bullets in slides:
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = s_title
            slide.shapes.title.text_frame.paragraphs[0].font.color.rgb = RGBColor(0x6D, 0x28, 0xD9)
            tf = slide.placeholders[1].text_frame
            tf.clear()
            for idx, b_txt in enumerate(bullets):
                p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
                p.text = b_txt
                p.font.size = Pt(18)
                p.level = 0
        prs.save(str(out_path))
        return out_path

    raise ValueError(f"Skill belum terimplementasi: {norm}")


def read_pdf_text(pdf_path: Path, *, max_chars: int = 8000) -> str:
    """Extract text from a PDF file using lightweight pure-Python pypdf."""
    from pypdf import PdfReader

    reader = PdfReader(str(pdf_path))
    chunks: list[str] = []
    total = 0
    for page in reader.pages[:40]:
        txt = (page.extract_text() or "").strip()
        if txt:
            chunks.append(txt)
            total += len(txt)
            if total >= max_chars:
                break
    return "\n\n".join(chunks)[:max_chars]


def skill_category(skill: str) -> str:
    norm = (skill or "").strip().lower()
    if not norm.startswith("/"):
        norm = "/" + norm
    return _SKILL_SUBDIR.get(norm, ("Lainnya", ".txt", "Lainnya"))[2]
