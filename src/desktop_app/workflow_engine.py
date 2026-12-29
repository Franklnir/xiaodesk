"""DAG workflow runner for XiaoDesk Visual Automation (Node 1 -> Node 2 -> Node 3)."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import urllib.request
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from src.desktop_app.database import XiaoDeskDatabase
from src.desktop_app.doc_skills import generate_document, read_pdf_text, skill_category
from src.desktop_app.security import clamp_prompt, resolve_whitelisted_path
from src.desktop_app.wa_client import WaBridgeClient


def topological_order(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort workflow nodes in DAG execution order; raises ValueError on cycles."""
    by_id = {n["nd_id"]: n for n in nodes}
    indeg: dict[str, int] = {nid: 0 for nid in by_id}
    adj: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        s = e.get("source_nd_id")
        t = e.get("target_nd_id")
        if s in by_id and t in by_id and s != t:
            adj[s].append(t)
            indeg[t] += 1
    q = deque(sorted([nid for nid, deg in indeg.items() if deg == 0], key=lambda k: (by_id[k].get("pos_x", 0), by_id[k].get("pos_y", 0))))
    ordered: list[dict[str, Any]] = []
    while q:
        nid = q.popleft()
        ordered.append(by_id[nid])
        for nxt in adj[nid]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                q.append(nxt)
    if len(ordered) != len(by_id):
        raise ValueError("Alur automation memiliki garis panah melingkar (cycle). Hapus panah yang berputar balik.")
    return ordered


def validate_workflow_nodes(nodes: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Strict validation preventing empty workflows, blank node prompts, or missing required fields."""
    issues: list[dict[str, str]] = []
    if not nodes:
        return [{"nd_id": "", "label": "Workflow", "field": "nodes", "message": "Workflow belum memiliki node — tambahkan minimal 1 node sebelum menyimpan."}]
    for i, n in enumerate(nodes, start=1):
        nid = str(n.get("nd_id") or "")
        lbl = str(n.get("label") or f"Node #{i}").strip() or f"Node #{i}"
        ntype = str(n.get("node_type") or "").strip().lower()
        cfg = n.get("config") or {}
        prompt = str(n.get("prompt") or "").strip()
        if not str(n.get("label") or "").strip():
            issues.append({"nd_id": nid, "label": lbl, "field": "label", "message": f"Node #{i}: Label tidak boleh kosong."})
        if ntype == "url" and not str(cfg.get("url") or "").strip():
            issues.append({"nd_id": nid, "label": lbl, "field": "url", "message": f"Node '{lbl}': URL browser wajib diisi."})
        if ntype == "folder" and not str(cfg.get("path") or "").strip():
            issues.append({"nd_id": nid, "label": lbl, "field": "path", "message": f"Node '{lbl}': Path folder/file wajib diisi."})
        if not prompt:
            issues.append({"nd_id": nid, "label": lbl, "field": "prompt", "message": f"Node '{lbl}': Prompt / instruksi wajib diisi dan tidak boleh kosong."})
    return issues


def _clean_snapshot_text(raw: str, max_chars: int = 900) -> str:
    """Strip noisy ARIA tree syntax ([ref=...], root, anchor) so non-BYOK fallback outputs stay readable."""
    import re

    out: list[str] = []
    for ln in str(raw or "").splitlines():
        s = re.sub(r"\s*\[ref=[^\]]*\]", "", ln).strip()
        if not s:
            continue
        low = s.lower()
        if low in ("root", "generic", "region", "group", "navigation", "main", "banner", "contentinfo", "list", "listitem", "heading", "paragraph", "anchor", "image", "button"):
            continue
        if low.startswith("anchor ") or low.startswith("url=http") or low.startswith("instruksi:"):
            continue
        if low.startswith("akun/profil:"):
            continue
        # Strip Ego Lite tab header stubs like [p1 "Edlink | ..."]
        if re.match(r'^\[p\d+\s+".*"\]$', s, flags=re.IGNORECASE):
            continue
        s = re.sub(r'^text\s+"(.*)"$', r"\1", s)
        out.append(s)
    dedup: list[str] = []
    for s in out:
        if not dedup or dedup[-1] != s:
            dedup.append(s)
    text = "\n".join(dedup).strip()
    return text[:max_chars] if len(text) > max_chars else text


class _NodeAttemptError(RuntimeError):
    """Error carrying the list of recovery attempts tried on a node."""

    def __init__(self, message: str, *, attempts: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.attempts = list(attempts or [])


def _detect_page_blocker(url: str, title: str, snapshot: str, prompt: str) -> tuple[str, str, str]:
    """Detect CAPTCHA, login/SSO wall, or unloaded stub page before downstream nodes fire."""
    import re

    low_url = str(url or "").lower()
    low_title = str(title or "").lower()
    low_snap = str(snapshot or "").lower()
    combined = f"{low_title}\n{low_snap}"

    if any(k in combined for k in ("recaptcha", "hcaptcha", "cloudflare turnstile", "verify you are human", "bukan robot", "verifikasi bahwa anda manusia")):
        return (
            "captcha_blocked",
            f"Terdeteksi CAPTCHA / verifikasi manusia di {url or title}. XiaoDesk tidak melewati CAPTCHA secara otomatis.",
            "Selesaikan CAPTCHA langsung di jendela Ego Lite, lalu ulangi dari node ini ('Ulang dari Node Ini').",
        )

    login_url_hit = bool(re.search(r"(/login\b|/signin\b|/sign-in\b|/auth\b|sso_attempt=|accounts\.google\.com/(?:v3/signin|o/oauth2))", low_url))
    login_snap_hit = any(k in low_snap for k in (
        "masuk dengan google",
        "sign in with google",
        "continue with google",
        "lanjutkan dengan google",
        "masukkan kata sandi",
        "enter your password",
        'textbox "password"',
        "lupa kata sandi",
    ))
    if login_url_hit or login_snap_hit:
        return (
            "needs_login",
            f"Halaman berhenti di gerbang LOGIN ({url or title}), belum masuk ke isi/tugas yang diminta prompt.",
            "Buka tab tersebut di Ego Lite dan login ke akun yang benar (atau biarkan XiaoZhi membantu klik tombol 'Login dengan Google' via ego.act memakai profil Google yang dipilih). Jangan bagikan password. Setelah masuk, ulangi dari node ini.",
        )

    # Check if snapshot only contains tab header stub + empty ARIA containers (e.g. "root\n  status")
    body_lines: list[str] = []
    _empty_aria = frozenset({"root", "status", "generic", "none", "presentation", "progressbar", "region", "main"})
    for ln in str(snapshot or "").splitlines():
        s = re.sub(r"\s*\[ref=[^\]]*\]", "", ln).strip()
        if not s:
            continue
        if re.match(r'^\[p\d+\s+".*"\]$', s, flags=re.IGNORECASE):
            continue
        if s.lower() in _empty_aria:
            continue
        body_lines.append(s)
    if str(snapshot or "").strip() and not body_lines:
        return (
            "empty_page",
            f"Halaman {url or title} baru menampilkan judul tab (isi halaman belum termuat / kosong setelah beberapa percobaan).",
            "Coba periksa tab di Ego Lite atau biarkan XiaoZhi memanggil ego.snapshot(scope='full_page') / ego.inspect_dom setelah halaman selesai loading.",
        )
    return ("", "", "")


def _prompt_needs_browser_action(prompt: str) -> bool:
    low = str(prompt or "").lower()
    return any(k in low for k in (
        "login", "masuk", "klik", "cari", "cek", "ada berapa",
        "daftar tugas", "buka menu", "filter", "isi", "submit", "download", "unduh", "scroll",
        "upload", "unggah", "kirim", "baca", "hitung", "jawab", "ringkas", "rangkum", "susun",
        "pilih", "tulis", "buatkan", "temukan", "periksa", "catat", "simpulkan", "analisis",
        "lihat", "ambil", "kerjakan", "tanya", "minta", "blusukan", "proses", "pantau",
    ))


def _looks_like_lazy_output(text: str, prompt: str) -> str:
    """Return a rejection reason when AI verification data is empty/prompt-echo/raw snapshot noise."""
    t = str(text or "").strip()
    p = str(prompt or "").strip()
    if not t:
        return "kosong — isi 'extracted_data' dengan hasil nyata yang sudah diverifikasi."
    low = t.lower()
    if p and low == p.lower():
        return "isinya hanya mengulang kalimat prompt node."
    if "[p1 \"" in low or "[p2 \"" in low or "@ref" in low or low.startswith("root\n"):
        return "isinya snapshot mentah ARIA, bukan hasil yang sudah dipahami."
    if p and len(re.sub(r"\s+", "", t)) < 6:
        return "terlalu pendek untuk dianggap hasil nyata."
    return ""


def _safe_node_directive(nd: dict[str, Any], order: int) -> dict[str, Any]:
    """Return full non-secret node settings & prompt so AI obeys the exact node configuration."""
    raw_cfg = nd.get("config") or {}
    cfg = {
        k: v
        for k, v in raw_cfg.items()
        if k not in (
            "api_key",
            "token",
            "password",
            "login_password",
            "clear_login_password",
            "enc_password",
            "secret",
        )
    }
    return {
        "order": order,
        "nd_id": str(nd.get("nd_id") or ""),
        "label": str(nd.get("label") or ""),
        "node_type": str(nd.get("node_type") or ""),
        "skill": str(nd.get("skill") or ""),
        "prompt": str(nd.get("prompt") or "").strip(),
        "config": cfg,
    }


def validate_wa_readiness(
    message: str,
    *,
    file_path: str = "",
    upstream_steps: list[dict[str, Any]] | None = None,
    node_prompt: str = "",
) -> tuple[bool, list[str]]:
    """Enforce 'plate & cook first before serving': refuse sending raw/incomplete/login output to WhatsApp."""
    import re

    reasons: list[str] = []
    for st in upstream_steps or []:
        nt = str(st.get("node_type") or "").lower()
        if nt == "wa":
            continue
        status = str(st.get("status") or "").lower()
        lbl = str(st.get("label") or st.get("nd_id") or "node")
        if status not in ("success", "skipped"):
            reasons.append(f"Node sebelumnya '{lbl}' belum selesai terkonfirmasi (status={status or 'pending'}).")
        pr = st.get("proof") or {}
        if pr.get("goal_status") in ("needs_login", "captcha_blocked", "empty_page", "failed"):
            reasons.append(f"Node '{lbl}' masih terhalang ({pr.get('goal_status')}).")

    raw_msg = str(message or "").strip()
    low = raw_msg.lower()
    if raw_msg:
        if any(bad in low for bad in ("[p1 \"", "[p2 \"", "[ref=", "sso_attempt=", "/login?", "masuk dengan google", "sign in with google")):
            reasons.append("Isi pesan masih mengandung mentahan tab/halaman login — bukan laporan siap baca.")
        if node_prompt and raw_msg.strip().lower() == node_prompt.strip().lower():
            reasons.append("Isi pesan hanya mengulang kalimat instruksi/prompt node.")
        if node_prompt and low.startswith("hasil dari node"):
            reasons.append("Isi pesan hanya kalimat instruksi ('hasil dari node ...'), bukan laporan nyata.")
    if not file_path:
        if len(re.sub(r"\s+", "", raw_msg)) < 12:
            reasons.append("Isi pesan laporan terlalu pendek / kosong.")
        if "perlu login lebih lanjut" in low and "daftar tugas" in low:
            reasons.append("Laporan belum matang (masih menyuruh login lebih lanjut — selesaikan cek tugas dulu).")
    return (len(reasons) == 0, reasons)


def format_wa_report(
    body: str,
    *,
    title: str = "Laporan XiaoDesk",
    workflow_name: str = "",
    source_url: str = "",
    file_name: str = "",
    footer: str = "Dikirim otomatis oleh XiaoDesk",
    max_chars: int = 0,
) -> str:
    """Format a neat, mobile-friendly WhatsApp report without raw ARIA noise or ugly debug banners."""
    from datetime import datetime, timezone
    import re

    effective_max = int(max_chars or 0) or (1000 if str(file_name or "").strip() else 3200)

    clean_title = re.sub(r"\s+", " ", str(title or "Laporan XiaoDesk")).strip() or "Laporan XiaoDesk"
    ts = datetime.now(timezone.utc).astimezone().strftime("%d/%m/%Y %H:%M")
    header_lines = [f"*{clean_title}*"]
    if workflow_name.strip():
        header_lines.append(f"*Alur:* {workflow_name.strip()}")
    header_lines.append(f"*Waktu:* {ts}")
    if source_url.strip():
        header_lines.append(f"*Sumber:* {source_url.strip()[:120]}")
    if file_name.strip():
        header_lines.append(f"*Lampiran:* {file_name.strip()}")
    header_lines.append("──────────────────")
    header = "\n".join(header_lines)
    tail = f"\n\n_{footer}_" if footer else ""

    raw_body = str(body or "").strip()
    has_own_header = bool(re.search(r"^\*[^*\n]*laporan[^*\n]*\*", raw_body, flags=re.I))
    # Normalize markdown headings, **double-bold** -> *WA bold*, bullets, and strip duplicate footers/headers
    pretty_lines: list[str] = []
    for ln in raw_body.splitlines():
        s = ln.strip()
        if not s:
            if pretty_lines and pretty_lines[-1] != "":
                pretty_lines.append("")
            continue
        low = s.lower()
        if low.startswith("[ringkasan mentah") or low.startswith("instruksi:"):
            continue
        if "dikirim otomatis oleh xiaodesk" in low:
            continue
        if low.startswith("url: http") and source_url and source_url.strip() in s:
            continue
        # Convert markdown **bold** to WhatsApp single *bold*
        s = re.sub(r"\*\*(.+?)\*\*", r"*\1*", s)
        if s.startswith("#"):
            heading = re.sub(r"^#+\s*", "", s).strip()
            if heading:
                pretty_lines.append(f"*{heading}*")
            continue
        if s.startswith(("- ", "* ")):
            pretty_lines.append("• " + s[2:].strip())
            continue
        pretty_lines.append(s)

    cleaned_body = "\n".join(pretty_lines).strip() or "Tidak ada rincian tambahan."
    if has_own_header:
        # Don't double-wrap header if AI already included a clean *Laporan ...* header!
        budget = max(200, effective_max - len(tail) - 4)
        if len(cleaned_body) > budget:
            cut = cleaned_body[:budget]
            nl = cut.rfind("\n")
            end = nl if nl > budget * 0.6 else budget
            cleaned_body = cut[:end].rstrip(" ,;:-") + "…"
        return f"{cleaned_body}{tail}"
    budget = max(200, effective_max - len(header) - len(tail) - 4)
    if len(cleaned_body) > budget:
        cut = cleaned_body[:budget]
        nl = cut.rfind("\n")
        sp = cut.rfind(" ")
        end = nl if nl > budget * 0.6 else (sp if sp > budget * 0.6 else budget)
        cleaned_body = cut[:end].rstrip(" ,;:-") + "…"
    return f"{header}\n{cleaned_body}{tail}"


def _call_byok_llm(
    prompt: str,
    context: str,
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str = "",
) -> str:
    """Optional OpenAI-compatible BYOK completion for obeying node prompts accurately."""
    url = base_url.rstrip("/") + "/chat/completions"
    sys_msg = system_prompt or (
        "Kamu adalah eksekutor node otomasi XiaoDesk. Patuhi instruksi node secara akurat "
        "berdasarkan data masukan. Jawab langsung hasilnya dalam Bahasa Indonesia yang rapi "
        "tanpa mengulang kalimat instruksi."
    )
    payload = {
        "model": model or "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": f"Instruksi: {prompt}\n\nData masukan:\n{context[:6000]}"},
        ],
        "max_tokens": 900,
        "temperature": 0.2,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        parsed = json.loads(resp.read().decode("utf-8"))
        return str(parsed["choices"][0]["message"]["content"]).strip()


def suggest_fix_hint(node_type: str, error_msg: str) -> str:
    """Turn common execution errors into actionable Indonesian fix guidance."""
    low = (error_msg or "").lower()
    if "whatsapp belum terhubung" in low or "pairing" in low:
        return "Buka XiaoDesk Desktop → menu WhatsApp → hubungkan 1 nomor via QR Code atau Pairing Code, lalu ulangi dari node ini."
    if "akses ditolak" in low or "whitelist" in low:
        return "Tambahkan folder tersebut di XiaoDesk Desktop → Pengaturan → Folder Whitelist, lalu ulangi dari node ini."
    if "navigationtimeout" in low or "timeout" in low or "waitforloadstate" in low:
        return "Halaman lambat/timeout saat memuat penuh. XiaoDesk sudah mencoba ulang di tab baru; periksa koneksi atau refresh tab di Ego Lite lalu ulangi dari node ini."
    if "javascript dialog" in low or "unresponsive" in low or "did not answer after page.stoploading" in low:
        return "Tab Ego Lite sedang tertahan dialog popup atau loading macet. Tutup dialog/refresh tab tersebut di Ego Lite, lalu ulangi dari node ini."
    if "ego lite" in low or "ego-browser" in low:
        return "Pastikan Ego Lite sudah terpasang dan aktif di Windows, lalu ulangi dari node ini."
    if "cycle" in low or "melingkar" in low:
        return "Perbaiki panah melingkar di canvas Automation XiaoDesk Desktop."
    if node_type == "url" and ("url" in low or "kosong" in low):
        return "Isi URL lengkap (https://...) pada node Browser di menu Automation."
    if node_type == "folder" and ("tidak ditemukan" in low or "kosong" in low):
        return "Periksa ulang path folder/file pada node Folder di menu Automation."
    if node_type == "wa":
        return "Cek koneksi WhatsApp di menu WhatsApp, lalu ulangi dari node WhatsApp."
    return "Periksa detail error node ini di XiaoDesk Desktop → Automation → Riwayat Run, perbaiki pengaturan node, lalu klik 'Ulang dari Node Ini'."


def _resolve_node_index(ordered: list[dict[str, Any]], target: str) -> int:
    """Resolve 1-based node number ('2', 'node 2'), nd_id, or label substring to 0-based index."""
    import re

    raw = str(target or "").strip()
    if not raw:
        return -1
    for i, n in enumerate(ordered):
        if n["nd_id"].lower() == raw.lower():
            return i
    low = raw.lower()
    indo = {"satu": 1, "pertama": 1, "dua": 2, "kedua": 2, "tiga": 3, "ketiga": 3, "empat": 4, "lima": 5}
    m = re.search(r"\b(\d+)\b", low)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(ordered):
            return idx
    for word, num in indo.items():
        if re.search(rf"\b{word}\b", low) and 0 <= num - 1 < len(ordered):
            return num - 1
    for i, n in enumerate(ordered):
        if low in str(n.get("label") or "").lower():
            return i
    return -1


def _record_automation_lesson(vault_dir: Path | None, *, wf_name: str, node_label: str, error: str, fix_hint: str) -> None:
    """Append concise deduplicated failure lesson into Obsidian lessons/AUTO_LESSONS.md."""
    if vault_dir is None:
        return
    try:
        from datetime import datetime, timezone
        from src.mcp.tools.memory.service import redact_secrets

        lessons_dir = Path(vault_dir) / "lessons"
        lessons_dir.mkdir(parents=True, exist_ok=True)
        path = lessons_dir / "AUTO_LESSONS.md"
        safe_err = redact_secrets(error).replace("\n", " ").strip()[:160]
        safe_hint = redact_secrets(fix_hint).replace("\n", " ").strip()[:160]
        ts = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
        entry_key = f"- **Automation: {wf_name} → {node_label}**"
        line = f"{entry_key} (`{ts}`) — `{safe_err}` | Saran: {safe_hint}"
        existing = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else "# Pelajaran Otomatis (Berhasil vs Jangan Diulang)\n"
        lines = existing.splitlines()
        # Deduplicate by workflow + node key (replace older row with newest error/hint)
        lines = [ln for ln in lines if not ln.startswith(entry_key)]
        if "## Kegagalan Automation (Otomatis)" not in lines:
            lines.extend(["", "## Kegagalan Automation (Otomatis)"])
        lines.append(line)
        path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    except Exception:
        pass


class WorkflowRunner:
    """Orchestrator executing automation DAGs with pre-flight check, live node tracking, paused/skip, proofs, and in-place retry."""

    def __init__(
        self,
        *,
        db: XiaoDeskDatabase,
        output_dir: Path,
        ego_service: Any,
        wa_client: WaBridgeClient,
        vault_dir: Path | None = None,
    ) -> None:
        self._db = db
        self._output_dir = Path(output_dir).resolve()
        self._ego = ego_service
        self._wa = wa_client
        self._vault_dir = Path(vault_dir).resolve() if vault_dir is not None else (self._output_dir.parent / "Riwayat")
        self._lock = threading.RLock()
        self._cancel_flags: dict[str, threading.Event] = {}

    def preflight_check(self, wf_id: str) -> dict[str, Any]:
        """Fast (<100ms) pre-flight check before starting Node 1: catches missing prerequisites upfront."""
        from src.utils.platform_support import find_ego_binary

        wf = self._db.get_workflow(wf_id)
        if not wf:
            return {"ready": False, "blockers": [f"Workflow '{wf_id}' tidak ditemukan."], "warnings": [], "checks": []}
        nodes = wf.get("nodes") or []
        edges = wf.get("edges") or []
        blockers: list[str] = []
        warnings: list[str] = []
        checks: list[dict[str, str]] = []

        if not nodes:
            blockers.append("Workflow belum memiliki node.")
            return {"ready": False, "blockers": blockers, "warnings": warnings, "checks": checks}

        try:
            ordered = topological_order(nodes, edges)
            checks.append({"item": "Alur DAG", "status": "ok", "detail": f"{len(ordered)} node siap berurutan."})
        except ValueError as exc:
            blockers.append(str(exc))
            checks.append({"item": "Alur DAG", "status": "error", "detail": str(exc)})
            return {"ready": False, "blockers": blockers, "warnings": warnings, "checks": checks}

        has_wa = any(n["node_type"] == "wa" for n in ordered)
        if has_wa:
            wa_st = self._wa.status() if hasattr(self._wa, "status") else {"status": "disconnected"}
            if wa_st.get("status") == "connected":
                checks.append({"item": "WhatsApp", "status": "ok", "detail": f"Terhubung ({wa_st.get('phone', '-')})."})
            else:
                msg = "WhatsApp belum terhubung — node WhatsApp akan berhenti kecuali dipair dulu."
                blockers.append(msg)
                checks.append({"item": "WhatsApp", "status": "error", "detail": msg})

        roots = self.allowed_roots()
        for n in ordered:
            nt = n["node_type"]
            cfg = n.get("config") or {}
            lbl = n["label"]
            if nt == "url":
                if not str(cfg.get("url") or "").strip() and not str(n.get("prompt") or "").strip():
                    blockers.append(f"Node '{lbl}': URL dan prompt masih kosong.")
                elif not find_ego_binary():
                    warnings.append(f"Node '{lbl}': CLI Ego Lite belum terdeteksi.")
                else:
                    sp_cfg = str(cfg.get("space") or "").strip()
                    detail_txt = str(cfg.get("url") or n.get("prompt"))[:70] + (f" [space: {sp_cfg}]" if sp_cfg else "")
                    checks.append({"item": f"Browser ({lbl})", "status": "ok", "detail": detail_txt})
            elif nt == "folder":
                raw_p = str(cfg.get("path") or "").strip()
                try:
                    resolve_whitelisted_path(raw_p, roots)
                    checks.append({"item": f"Folder ({lbl})", "status": "ok", "detail": raw_p[:80]})
                except ValueError as exc:
                    blockers.append(f"Node '{lbl}': {exc}")
                    checks.append({"item": f"Folder ({lbl})", "status": "error", "detail": str(exc)})

        # BYOK API key is OPTIONAL: XiaoZhi (MCP) can summarize and send neat WA reports directly too.
        has_ai_node = any(n["node_type"] in ("prompt", "wa", "skill") and str(n.get("prompt") or "").strip() for n in ordered)
        if has_ai_node and not str(self._db.get_setting("llm_api_key", "") or "").strip():
            warnings.append(
                "BYOK opsional belum diisi — lewat XiaoZhi MCP, XiaoZhi sendiri bisa membaca data & mengirim laporan rapi via automation.send_wa."
            )

        val_issues = validate_workflow_nodes(nodes)
        for iss in val_issues:
            if iss["field"] == "prompt":
                warnings.append(iss["message"])

        # Warn if this exact workflow failed recently
        recent_runs = self._db.list_runs(wf_id=wf_id, limit=3)
        last_fail = next((r for r in recent_runs if r.get("status") == "error"), None)
        if last_fail:
            warnings.append(
                f"Riwayat sebelumnya ({last_fail['run_id']}) berhenti di: {last_fail.get('current_node_label') or last_fail.get('error', '')[:90]}."
            )

        return {
            "ready": len(blockers) == 0,
            "wf_id": wf_id,
            "workflow_name": wf["name"],
            "blockers": blockers,
            "warnings": warnings,
            "checks": checks,
        }

    def allowed_roots(self) -> list[Path]:
        raw_list = self._db.get_setting("folder_whitelist", [], is_json=True) or []
        roots = [self._output_dir]
        for item in raw_list:
            txt = str(item or "").strip()
            if txt:
                p = Path(txt).expanduser()
                if p.exists():
                    roots.append(p.resolve())
        return roots

    def cancel_run(self, run_id: str) -> bool:
        with self._lock:
            ev = self._cancel_flags.get(run_id)
            if ev is None:
                return False
            ev.set()
            return True

    def cancel_all_runs(self) -> int:
        with self._lock:
            count = 0
            for ev in self._cancel_flags.values():
                if not ev.is_set():
                    ev.set()
                    count += 1
            return count

    def run_workflow_sync(
        self,
        wf_id: str,
        *,
        req_id: str = "",
        max_steps: int = 0,
        defer_wa: bool = False,
    ) -> dict[str, Any]:
        wf = self._db.get_workflow(wf_id)
        if not wf:
            return {"status": "error", "message": f"Workflow '{wf_id}' tidak ditemukan."}
        nodes = wf.get("nodes") or []
        edges = wf.get("edges") or []
        if not nodes:
            return {"status": "error", "message": "Workflow belum memiliki node."}
        try:
            ordered = topological_order(nodes, edges)
        except ValueError as exc:
            err_msg = str(exc)
            return {
                "status": "error",
                "error": err_msg,
                "message": err_msg,
                "fix_hint": suggest_fix_hint("dag", err_msg),
            }
        preflight = self.preflight_check(wf_id)
        run_id = self._db.create_run(wf_id, req_id=req_id, total_nodes=len(ordered))
        # Pre-seed pending step rows so live status shows every node immediately
        for idx, n in enumerate(ordered, start=1):
            self._db.record_run_step(
                run_id=run_id,
                nd_id=n["nd_id"],
                node_type=n["node_type"],
                label=n["label"],
                status="pending",
                step_order=idx,
                req_id=req_id,
            )
        res = self._execute_ordered_into_run(
            run_id=run_id,
            wf_id=wf_id,
            wf_name=wf["name"],
            ordered=ordered,
            edges=edges,
            start_index=0,
            prior_results={},
            req_id=req_id,
            max_steps=max(0, int(max_steps or 0)),
            defer_wa=bool(defer_wa),
        )
        res["preflight"] = preflight
        return res

    def retry_run_sync(
        self,
        run_id: str,
        *,
        from_node: str = "",
        req_id: str = "",
        max_steps: int = 0,
        skip_node: str = "",
    ) -> dict[str, Any]:
        """Retry/resume an existing run_id IN-PLACE from any node (never creates a duplicate run row)."""
        existing = self._db.get_run(run_id)
        if not existing:
            return {"status": "error", "message": f"Riwayat run '{run_id}' tidak ditemukan."}
        wf_id = existing["wf_id"]
        wf = self._db.get_workflow(wf_id)
        if not wf:
            return {"status": "error", "message": f"Workflow '{wf_id}' sudah dihapus."}
        nodes = wf.get("nodes") or []
        edges = wf.get("edges") or []
        try:
            ordered = topological_order(nodes, edges)
        except ValueError as exc:
            err_msg = str(exc)
            return {
                "status": "error",
                "error": err_msg,
                "message": err_msg,
                "fix_hint": suggest_fix_hint("dag", err_msg),
            }
        if not ordered:
            return {"status": "error", "message": "Workflow belum memiliki node."}

        steps_by_nd = {s["nd_id"]: s for s in (existing.get("steps") or [])}
        # Optional explicit skip_node (marks that node skipped, then resumes right after it!)
        skip_idx = _resolve_node_index(ordered, skip_node) if skip_node else -1
        if skip_idx >= 0:
            sn = ordered[skip_idx]
            self._db.record_run_step(
                run_id=run_id,
                nd_id=sn["nd_id"],
                node_type=sn["node_type"],
                label=sn["label"],
                status="skipped",
                step_order=skip_idx + 1,
                req_id=req_id or existing.get("req_id", ""),
                proof={"kind": "user_skipped", "reason": "Dilewati atas permintaan pengguna."},
                error="",
                fix_hint="",
            )
            steps_by_nd[sn["nd_id"]] = {"status": "skipped", "proof": {"kind": "user_skipped"}}
            start_idx = skip_idx + 1
        else:
            start_idx = _resolve_node_index(ordered, from_node)
            if start_idx < 0:
                start_idx = 0
                for i, n in enumerate(ordered):
                    st = steps_by_nd.get(n["nd_id"], {}).get("status", "pending")
                    if st not in ("success", "skipped"):
                        start_idx = i
                        break

        # Reuse verified upstream outputs for nodes BEFORE start_idx
        prior_results: dict[str, dict[str, Any]] = {}
        for i in range(min(start_idx, len(ordered))):
            nd = ordered[i]
            prev_step = steps_by_nd.get(nd["nd_id"])
            if prev_step and prev_step.get("status") == "success":
                prior_results[nd["nd_id"]] = {
                    "text": prev_step.get("output_text", ""),
                    "file_id": prev_step.get("output_file_id", ""),
                    "file_path": prev_step.get("output_file_path", ""),
                    "proof": prev_step.get("proof", {}),
                }
            elif prev_step and prev_step.get("status") == "skipped":
                is_user_skip = (prev_step.get("proof") or {}).get("kind") == "user_skipped"
                carried_text = ""
                if is_user_skip:
                    # Carry forward nearest non-empty upstream text so downstream nodes still run cleanly!
                    for j in range(i - 1, -1, -1):
                        anc = steps_by_nd.get(ordered[j]["nd_id"])
                        if anc and anc.get("status") == "success" and anc.get("output_text"):
                            carried_text = anc.get("output_text", "")
                            break
                prior_results[nd["nd_id"]] = {
                    "skipped": not is_user_skip,
                    "user_skipped": is_user_skip,
                    "text": carried_text,
                }

        # If skipping the very last node, finalize cleanly!
        if start_idx >= len(ordered):
            self._db.finish_run(
                run_id,
                status="success",
                summary="Semua node selesai (termasuk yang dilewati).",
                completed_nodes=len(ordered),
                total_nodes=len(ordered),
            )
            return {"status": "success", "run_id": run_id, "req_id": req_id, "error": "", "fix_hint": "", "run": self._db.get_run(run_id)}

        from_nd_id = ordered[start_idx]["nd_id"]
        eff_req_id = req_id or existing.get("req_id", "")
        self._db.reopen_run_for_retry(
            run_id,
            from_nd_id=from_nd_id,
            total_nodes=len(ordered),
            completed_nodes=len(prior_results),
            req_id=eff_req_id,
        )
        for i in range(start_idx, len(ordered)):
            n = ordered[i]
            if n["nd_id"] not in steps_by_nd:
                self._db.record_run_step(
                    run_id=run_id,
                    nd_id=n["nd_id"],
                    node_type=n["node_type"],
                    label=n["label"],
                    status="pending",
                    step_order=i + 1,
                    req_id=eff_req_id,
                )

        return self._execute_ordered_into_run(
            run_id=run_id,
            wf_id=wf_id,
            wf_name=wf["name"],
            ordered=ordered,
            edges=edges,
            start_index=start_idx,
            prior_results=prior_results,
            req_id=eff_req_id,
            max_steps=max(0, int(max_steps or 0)),
        )

    def submit_node_plan(
        self,
        run_id: str,
        nd_id: str = "",
        *,
        goal: str = "",
        checklist: str | list[str] = "",
        done_when: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        """Phase 'PAHAMI': persist AI's understanding/checklist for a paused node before acting."""
        from datetime import datetime, timezone

        run = self._db.get_run(run_id) if str(run_id or "").strip() else None
        if not run:
            return {"status": "error", "message": f"Riwayat run '{run_id}' tidak ditemukan."}
        wf = self._db.get_workflow(run["wf_id"])
        if not wf:
            return {"status": "error", "message": "Workflow sudah dihapus."}
        ordered = topological_order(wf.get("nodes") or [], wf.get("edges") or [])
        target = str(nd_id or "").strip() or str(run.get("current_nd_id") or "")
        idx = _resolve_node_index(ordered, target)
        if idx < 0:
            return {"status": "error", "message": f"Node '{target}' tidak ditemukan di workflow ini."}
        nd = ordered[idx]
        nid = nd["nd_id"]
        steps = run.get("steps") or []
        step = next((s for s in steps if s.get("nd_id") == nid), None) or {}
        proof = dict(step.get("proof") or {})
        if step.get("status") == "success":
            return {
                "status": "info",
                "message": "Node ini sudah terverifikasi selesai — tidak perlu plan lagi.",
                "phase": "",
                "run_id": run_id,
                "run": run,
            }
        phase_now = str(run.get("phase") or proof.get("goal_status") or "")
        if phase_now not in ("", "needs_ai_plan", "needs_ai_action"):
            return {
                "status": "info",
                "message": f"Phase saat ini '{phase_now or 'normal'}' — plan_node hanya untuk phase needs_ai_plan / needs_ai_action.",
                "phase": phase_now,
                "run_id": run_id,
                "run": run,
            }
        g = str(goal or "").strip()
        d_when = str(done_when or "").strip()
        if not g:
            return {"status": "error", "message": "'goal' wajib diisi: apa tujuan node ini sesuai prompt."}
        if not d_when:
            return {"status": "error", "message": "'done_when' wajib diisi: bukti apa yang membuktikan node ini selesai."}
        if isinstance(checklist, list):
            raw_items = [str(x).strip() for x in checklist]
        else:
            raw_items = re.split(r"[\n;|]+", str(checklist or ""))
            if len(raw_items) == 1 and "," in raw_items[0]:
                raw_items = raw_items[0].split(",")
        items = [x.strip(" -•\t") for x in raw_items if x.strip(" -•\t")]
        if not items:
            return {"status": "error", "message": "'checklist' wajib berisi minimal 1 langkah konkret."}
        plan = {
            "goal": g[:400],
            "checklist": [x[:200] for x in items[:12]],
            "done_when": d_when[:400],
            "note": str(note or "").strip()[:300],
            "planned_at": datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S"),
        }
        proof["ai_plan"] = plan
        proof["goal_status"] = "needs_ai_action"
        proof["phase"] = "needs_ai_action"
        req_id = str(run.get("req_id") or "")
        self._db.record_run_step(
            run_id=run_id,
            nd_id=nid,
            node_type=nd["node_type"],
            label=nd["label"],
            status="paused",
            step_order=idx + 1,
            req_id=req_id,
            output_text=str(step.get("output_text") or ""),
            output_file_id=str(step.get("output_file_id") or ""),
            output_file_path=str(step.get("output_file_path") or ""),
            proof=proof,
            error="",
            fix_hint="Kerjakan checklist di space node memakai ego.* lalu automation.confirm_node(verified=true, extracted_data=...).",
        )
        done_cnt = sum(
            1
            for s in (self._db.get_run(run_id) or {}).get("steps") or []
            if s.get("status") in ("success", "skipped")
        )
        self._db.update_run_progress(
            run_id,
            current_nd_id=nid,
            current_node_label=f"AI paham Node {idx + 1}/{len(ordered)}: {nd['label']} — menunggu aksi & verifikasi",
            completed_nodes=done_cnt,
            total_nodes=len(ordered),
        )
        self._db.set_run_phase(run_id, "needs_ai_action")
        self._db.log_conversation(
            category="automation",
            actor="xiaozhi",
            direction="in",
            title=f"AI plan Node #{idx + 1} disimpan ({nd['label']})",
            detail=f"Goal: {plan['goal']}\nChecklist: " + " | ".join(plan["checklist"]) + f"\nDone when: {plan['done_when']}",
            status="confirmed",
            req_id=req_id,
            run_id=run_id,
            nd_id=nid,
        )
        directive = _safe_node_directive(nd, idx + 1)
        return {
            "status": "success",
            "phase": "needs_ai_action",
            "run_id": run_id,
            "nd_id": nid,
            "node_label": nd["label"],
            "node": directive,
            "plan": plan,
            "next_step": (
                "Phase sekarang needs_ai_action. Kerjakan checklist di space node memakai ego.* (read_text/extract/click/wait_for/upload_file/google_login dst), "
                "verifikasi bukti nyata, lalu panggil automation.confirm_node(run_id=..., nd_id=..., verified=true, extracted_data=..., note=...)."
            ),
            "run": self._db.get_run(run_id),
        }

    def verify_and_continue_node(
        self,
        run_id: str,
        nd_id: str = "",
        *,
        verified: bool = True,
        extracted_data: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        """Phase 'VERIFIKASI' + 'LANJUT': validate AI evidence then auto-continue to the next node."""
        from datetime import datetime, timezone

        run = self._db.get_run(run_id) if str(run_id or "").strip() else None
        if not run:
            return {"status": "error", "message": f"Riwayat run '{run_id}' tidak ditemukan."}
        wf = self._db.get_workflow(run["wf_id"])
        if not wf:
            return {"status": "error", "message": "Workflow sudah dihapus."}
        ordered = topological_order(wf.get("nodes") or [], wf.get("edges") or [])
        target = str(nd_id or "").strip() or str(run.get("current_nd_id") or "")
        idx = _resolve_node_index(ordered, target)
        if idx < 0:
            return {"status": "error", "message": f"Node '{target}' tidak ditemukan di workflow ini."}
        nd = ordered[idx]
        nid = nd["nd_id"]
        ntype = nd["node_type"]
        prompt = clamp_prompt(nd.get("prompt") or "")
        req_id = str(run.get("req_id") or "")
        steps = run.get("steps") or []
        step = next((s for s in steps if s.get("nd_id") == nid), None) or {}
        proof = dict(step.get("proof") or {})
        directive = _safe_node_directive(nd, idx + 1)
        if step.get("status") == "success":
            return {
                "status": "info",
                "confirmed": True,
                "message": "Node ini sudah berstatus success sebelumnya.",
                "phase": str(run.get("phase") or ""),
                "run": run,
            }
        if ntype == "wa":
            return {
                "status": "info",
                "message": (
                    "Node WhatsApp diselesaikan lewat automation.send_wa(run_id=..., title=..., message=<laporan rapi>, file_id=...) "
                    "setelah semua node sebelumnya terverifikasi — bukan lewat confirm_node."
                ),
                "node": directive,
            }
        phase_now = str(run.get("phase") or proof.get("goal_status") or "")
        plan = proof.get("ai_plan") or {}
        if not plan and phase_now in ("needs_ai_plan", "needs_ai_action", ""):
            return {
                "status": "error",
                "message": (
                    "PAHAMI DULU: panggil automation.plan_node(run_id=..., nd_id=..., goal=..., checklist=..., done_when=...) "
                    "sebelum confirm_node. Jangan hijaukan node tanpa rencana & bukti."
                ),
                "phase": phase_now,
                "node": directive,
                "run_id": run_id,
            }
        if not verified:
            proof["goal_status"] = "needs_ai_action"
            proof["phase"] = "needs_ai_action"
            proof["last_unverified_note"] = str(note or "")[:400]
            self._db.record_run_step(
                run_id=run_id,
                nd_id=nid,
                node_type=ntype,
                label=nd["label"],
                status="paused",
                step_order=idx + 1,
                req_id=req_id,
                output_text=str(step.get("output_text") or ""),
                proof=proof,
                error=str(note or "Belum terkonfirmasi sesuai prompt.")[:400],
                fix_hint="Ulangi node ini atau node sebelumnya, lalu confirm_node lagi setelah bukti nyata sesuai.",
            )
            self._db.set_run_phase(run_id, "needs_ai_action")
            self._db.log_conversation(
                category="automation",
                actor="xiaozhi",
                direction="in",
                title=f"Konfirmasi Node #{idx + 1} ({nd['label']}): BELUM SELESAI",
                detail=str(note or "")[:600],
                status="warn",
                req_id=req_id,
                run_id=run_id,
                nd_id=nid,
            )
            prev_nd = ordered[idx - 1] if idx > 0 else None
            retry_hint = f"automation.retry(run_id='{run_id}', from_node='{nid}') untuk mengulang node ini"
            if prev_nd:
                retry_hint += f", atau from_node='{prev_nd['nd_id']}' untuk mengulang node sebelumnya ('{prev_nd['label']}')"
            return {
                "status": "paused",
                "confirmed": False,
                "phase": "needs_ai_action",
                "run_id": run_id,
                "nd_id": nid,
                "node_label": nd["label"],
                "node": directive,
                "plan": plan,
                "retry_hint": retry_hint,
                "message": "Node ditandai BELUM selesai (tidak dihijaukan). Coba alternatif, ulangi node, atau laporkan jujur ke user.",
            }
        data = str(extracted_data or "").strip()
        lazy_reason = _looks_like_lazy_output(data, prompt)
        if lazy_reason:
            return {
                "status": "error",
                "confirmed": False,
                "message": (
                    f"extracted_data ditolak ({lazy_reason}) — isi hasil nyata yang sudah diverifikasi sesuai prompt & checklist. "
                    "Node tidak dihijaukan."
                ),
                "phase": "needs_ai_action",
                "node": directive,
                "plan": plan,
            }
        now_str = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        out_file_id = str(step.get("output_file_id") or "")
        out_file_path = str(step.get("output_file_path") or "")
        if ntype == "skill":
            chosen = str(nd.get("skill") or (nd.get("config") or {}).get("skill") or "/pdf").strip().lower()
            title = str((nd.get("config") or {}).get("title") or nd["label"] or "Output XiaoDesk").strip()
            filename = str((nd.get("config") or {}).get("filename") or "").strip()
            out_path = generate_document(
                chosen,
                content=data,
                output_dir=self._output_dir,
                title=title,
                filename=filename,
                prompt_note=prompt,
            )
            f_rec = self._db.upsert_file(
                out_path,
                category=skill_category(chosen),
                source_kind="skill",
                req_id=req_id,
                run_id=run_id,
                notes=prompt or title,
            )
            out_file_id = str(f_rec["file_id"])
            out_file_path = str(out_path)
            proof.update({
                "kind": "document",
                "skill": chosen,
                "file_id": out_file_id,
                "file_name": out_path.name,
                "path": out_file_path,
                "size_bytes": int(f_rec.get("size_bytes") or 0),
                "instruction": prompt,
                "needs_byok_llm": False,
            })
        elif ntype == "prompt":
            proof.setdefault("kind", "ai_content")
        else:
            proof.setdefault("kind", "web")
        proof.update({
            "confirmed": True,
            "confirmed_by": "mcp_ai",
            "confirm_note": str(note or "")[:400],
            "goal_status": "completed",
            "phase": "verified",
            "verified_at": now_str,
            "ai_plan": plan,
        })
        self._db.record_run_step(
            run_id=run_id,
            nd_id=nid,
            node_type=ntype,
            label=nd["label"],
            status="success",
            step_order=idx + 1,
            req_id=req_id,
            output_text=data,
            output_file_id=out_file_id,
            output_file_path=out_file_path,
            proof=proof,
            error="",
            duration_ms=int(step.get("duration_ms") or 0),
        )
        self._db.log_conversation(
            category="automation",
            actor="xiaozhi",
            direction="in",
            title=f"Konfirmasi Node #{idx + 1} ({nd['label']}): HIJAU / TERVERIFIKASI ✓",
            detail=(str(note or "") + "\n" + data[:500]).strip(),
            status="confirmed",
            req_id=req_id,
            run_id=run_id,
            nd_id=nid,
        )
        fresh = self._db.get_run(run_id) or {}
        steps_by = {s["nd_id"]: s for s in fresh.get("steps") or []}
        done_cnt = sum(1 for n in ordered if (steps_by.get(n["nd_id"]) or {}).get("status") in ("success", "skipped"))
        next_idx = idx + 1
        if next_idx >= len(ordered):
            self._db.finish_run(
                run_id,
                status="success",
                summary="Semua node terverifikasi selesai.",
                completed_nodes=done_cnt,
                total_nodes=len(ordered),
            )
            self._db.set_run_phase(run_id, "")
            return {
                "status": "success",
                "confirmed": True,
                "goal_status": "completed",
                "phase": "",
                "run_id": run_id,
                "node_confirmed": {"nd_id": nid, "label": nd["label"], "step_order": idx + 1},
                "message": "Semua node telah terverifikasi selesai ✓.",
                "run": self._db.get_run(run_id),
            }
        prior_results: dict[str, dict[str, Any]] = {}
        for i in range(next_idx):
            nd_i = ordered[i]
            st = steps_by.get(nd_i["nd_id"])
            if not st:
                continue
            if st.get("status") == "success":
                prior_results[nd_i["nd_id"]] = {
                    "text": st.get("output_text", ""),
                    "file_id": st.get("output_file_id", ""),
                    "file_path": st.get("output_file_path", ""),
                    "proof": st.get("proof") or {},
                }
            elif st.get("status") == "skipped":
                is_user_skip = (st.get("proof") or {}).get("kind") == "user_skipped"
                carried = ""
                if is_user_skip:
                    for j in range(i - 1, -1, -1):
                        anc = steps_by.get(ordered[j]["nd_id"])
                        if anc and anc.get("status") == "success" and anc.get("output_text"):
                            carried = anc.get("output_text", "")
                            break
                prior_results[nd_i["nd_id"]] = {
                    "skipped": not is_user_skip,
                    "user_skipped": is_user_skip,
                    "text": carried,
                }
        self._db.reopen_run_for_retry(
            run_id,
            from_nd_id=ordered[next_idx]["nd_id"],
            total_nodes=len(ordered),
            completed_nodes=done_cnt,
            req_id=req_id,
        )
        self._db.set_run_phase(run_id, "")
        res = self._execute_ordered_into_run(
            run_id=run_id,
            wf_id=run["wf_id"],
            wf_name=str(run.get("workflow_name") or wf.get("name") or ""),
            ordered=ordered,
            edges=wf.get("edges") or [],
            start_index=next_idx,
            prior_results=prior_results,
            req_id=req_id,
            max_steps=0,
            defer_wa=False,
        )
        res["confirmed"] = True
        res["node_confirmed"] = {"nd_id": nid, "label": nd["label"], "step_order": idx + 1}
        res["node_output"] = {"extracted_data": data[:2000], "file_id": out_file_id, "file_path": out_file_path}
        return res

    def resume_run(self, *, run_id: str = "", target: str = "") -> dict[str, Any]:
        """Return persisted phase + next directive for a paused/running run — works after session disconnect."""
        run = None
        if str(run_id or "").strip():
            run = self._db.get_run(str(run_id).strip())
        elif str(target or "").strip():
            wf, _idx = self._db.resolve_workflow_target(str(target).strip())
            if wf:
                runs = self._db.list_runs(wf_id=wf["wf_id"], limit=5)
                run = next((r for r in runs if r.get("status") in ("paused", "running")), runs[0] if runs else None)
        else:
            runs = self._db.list_runs(limit=10)
            run = next((r for r in runs if r.get("status") in ("paused", "running")), runs[0] if runs else None)
        if not run:
            return {"status": "info", "found": False, "message": "Belum ada riwayat automation untuk dilanjutkan."}
        rid = run["run_id"]
        wf = self._db.get_workflow(run["wf_id"])
        ordered = topological_order(wf.get("nodes") or [], wf.get("edges") or []) if wf else []
        phase = str(run.get("phase") or "")
        cur_nid = str(run.get("current_nd_id") or "")
        steps = run.get("steps") or []
        cur_step = next((s for s in steps if s.get("nd_id") == cur_nid), None) or {}
        proof = cur_step.get("proof") or {}
        if not phase:
            gs = str(proof.get("goal_status") or "")
            if gs in ("needs_ai_plan", "needs_ai_action", "waiting_wa_report", "needs_login", "captcha_blocked", "needs_user_login"):
                phase = gs
                if gs == "needs_login":
                    phase = "needs_login"
        idx = _resolve_node_index(ordered, cur_nid) if ordered else -1
        directive = _safe_node_directive(ordered[idx], idx + 1) if idx >= 0 else None
        plan = proof.get("ai_plan") or None
        next_actions: list[str] = []
        message = ""
        run_status = str(run.get("status") or "")
        if run_status == "success":
            next_actions = ["Run sudah selesai sukses — tidak ada yang perlu dilanjutkan."]
            message = "Run selesai."
        elif run_status == "error":
            next_actions = [f"Run error: perbaiki penyebab lalu panggil automation.retry(run_id='{rid}', from_node=...)."]
            message = str(run.get("error") or "Run error.")
        elif phase == "needs_ai_plan":
            next_actions = [
                "PAHAMI DULU: baca prompt & config node pada 'current_node'.",
                f"Panggil automation.plan_node(run_id='{rid}', nd_id='{cur_nid}', goal=..., checklist=..., done_when=...).",
                "Setelah plan tersimpan, kerjakan checklist via ego.* di space node lalu automation.confirm_node(verified=true, extracted_data=...).",
            ]
            message = "Menunggu rencana (plan) AI untuk node ini."
        elif phase == "needs_ai_action":
            checklist = (plan or {}).get("checklist") or []
            next_actions = [
                "Kerjakan checklist di space node memakai ego.*: " + ("; ".join(checklist) if checklist else "sesuai prompt node"),
                f"Verifikasi bukti nyata lalu automation.confirm_node(run_id='{rid}', nd_id='{cur_nid}', verified=true, extracted_data=..., note=...).",
                f"Jika belum sesuai: automation.confirm_node(verified=false, note=...) atau automation.retry(run_id='{rid}', from_node=...).",
            ]
            message = "Plan sudah tersimpan — lanjutkan aksi & verifikasi node."
        elif phase == "waiting_wa_report":
            next_actions = [
                f"Susun laporan rapi sesuai prompt node yang sudah terverifikasi lalu kirim via automation.send_wa(run_id='{rid}', title=..., message=..., file_id=...).",
                "JANGAN mengulang kalimat prompt mentah sebagai isi pesan.",
            ]
            message = "Semua data siap — menunggu laporan rapi AI ke WhatsApp."
        elif phase in ("needs_login", "needs_user_login") or str(proof.get("goal_status") or "") in ("needs_login", "needs_user_login"):
            phase = "needs_user_login"
            next_actions = [
                "Cek sesi memakai ego.session_check(space=..., page_label=...).",
                "Coba login otomatis lewat ego.google_login(url=..., account=..., space=...).",
                "Jika password/2FA/CAPTCHA muncul: minta user login manual di jendela Ego Lite, lalu lanjutkan automation.retry(run_id=..., from_node=...).",
            ]
            message = "Node berhenti di gerbang login — butuh login Google/user."
        elif phase == "captcha_blocked" or str(proof.get("goal_status") or "") == "captcha_blocked":
            next_actions = [
                "Terdeteksi CAPTCHA — DILARANG bypass. Minta user menyelesaikannya di Ego Lite lalu automation.retry(run_id=..., from_node=...).",
            ]
            message = "Node berhenti di CAPTCHA."
        else:
            next_actions = ["Cek step pada 'steps'; lanjutkan node yang masih paused memakai plan_node / confirm_node / retry."]
            message = f"Run berstatus {run_status or 'unknown'}."
        steps_summary = [
            {
                "order": s.get("step_order") or idx_s,
                "nd_id": s.get("nd_id", ""),
                "label": s.get("label", ""),
                "node_type": s.get("node_type", ""),
                "status": s.get("status", ""),
                "phase": (s.get("proof") or {}).get("phase", ""),
                "goal_status": (s.get("proof") or {}).get("goal_status", ""),
            }
            for idx_s, s in enumerate(steps, start=1)
        ]
        completed_work_summary = [
            {
                "order": s.get("step_order") or 0,
                "nd_id": s.get("nd_id", ""),
                "label": s.get("label", ""),
                "node_type": s.get("node_type", ""),
                "output_preview": str(s.get("output_text") or "")[:400],
                "file_id": str(s.get("output_file_id") or ""),
            }
            for s in steps
            if s.get("status") == "success"
        ]
        remaining_steps = [
            {
                "order": idx_r + 1,
                "nd_id": n.get("nd_id", ""),
                "label": n.get("label", ""),
                "node_type": n.get("node_type", ""),
                "status": next((s.get("status") for s in steps if s.get("nd_id") == n.get("nd_id")), "pending"),
            }
            for idx_r, n in enumerate(ordered)
            if next((s.get("status") for s in steps if s.get("nd_id") == n.get("nd_id")), "pending") not in ("success", "skipped")
        ]
        jump_options = [
            {
                "order": idx_j + 1,
                "nd_id": n.get("nd_id", ""),
                "label": n.get("label", ""),
                "node_type": n.get("node_type", ""),
                "status": next((s.get("status") for s in steps if s.get("nd_id") == n.get("nd_id")), "pending"),
            }
            for idx_j, n in enumerate(ordered)
        ]
        wf_disp = str(run.get("workflow_name") or run.get("wf_id") or "")
        confirm_prompt_for_user = (
            f"Sesi terakhir '{wf_disp}' ({rid}) berhenti di '{(directive or {}).get('label') or cur_nid}' "
            f"({len(completed_work_summary)}/{len(ordered)} node sudah terverifikasi, phase={phase or run_status}). "
            "Tanyakan ke user: 'Apakah kamu yakin ingin melanjutkan sesi yang terakhir ini? "
            "(atau ingin lompat langsung ke node lain / mengulang dari awal?)'"
            if run_status in ("paused", "error", "cancelled")
            else ""
        )
        return {
            "status": "success",
            "found": True,
            "run_id": rid,
            "wf_id": run.get("wf_id", ""),
            "workflow_name": wf_disp,
            "run_status": run_status,
            "phase": phase,
            "current_nd_id": cur_nid,
            "current_step_status": cur_step.get("status", ""),
            "current_node": directive,
            "plan": plan,
            "steps": steps_summary,
            "completed_work_summary": completed_work_summary,
            "remaining_steps": remaining_steps,
            "jump_options": jump_options,
            "confirm_prompt_for_user": confirm_prompt_for_user,
            "next_actions_for_ai": next_actions,
            "message": message,
            "run": run,
        }

    def jump_to_node(
        self,
        run_id: str,
        to_node: str,
        *,
        confirmed_by_user: bool = False,
        carried_data: str = "",
        note: str = "",
        req_id: str = "",
    ) -> dict[str, Any]:
        """Jump from current node to any target node (e.g. Node 1 -> Node 3 or WA) ONLY with user consent."""
        run = self._db.get_run(run_id) if str(run_id or "").strip() else None
        if not run:
            return {"status": "error", "message": f"Riwayat run '{run_id}' tidak ditemukan."}
        wf = self._db.get_workflow(run["wf_id"])
        if not wf:
            return {"status": "error", "message": "Workflow sudah dihapus."}
        ordered = topological_order(wf.get("nodes") or [], wf.get("edges") or [])
        target_idx = _resolve_node_index(ordered, to_node)
        if target_idx < 0:
            avail = [f"#{i + 1} {n['label']} ({n['nd_id']})" for i, n in enumerate(ordered)]
            return {"status": "error", "message": f"Node tujuan '{to_node}' tidak ditemukan.", "available_nodes": avail}
        dst = ordered[target_idx]
        if not confirmed_by_user:
            return {
                "status": "confirmation_required",
                "run_id": run_id,
                "to_node": {"order": target_idx + 1, "nd_id": dst["nd_id"], "label": dst["label"]},
                "ask_user": (
                    f"Apakah kamu yakin ingin melompat langsung ke Node #{target_idx + 1}: "
                    f"'{dst['label']}' (melewati node di antaranya)?"
                ),
                "message": "Konfirmasi user wajib sebelum melompati node. Set confirmed_by_user=true bila user setuju.",
            }

        eff_req = req_id or str(run.get("req_id") or "")
        steps_by = {s["nd_id"]: s for s in (run.get("steps") or [])}
        prior_results: dict[str, dict[str, Any]] = {}
        last_good_text = str(carried_data or "").strip()
        last_fid = ""
        last_fpath = ""

        for i in range(target_idx):
            nd_i = ordered[i]
            st = steps_by.get(nd_i["nd_id"])
            if st and st.get("status") == "success":
                txt = str(st.get("output_text") or "")
                prior_results[nd_i["nd_id"]] = {
                    "text": txt,
                    "file_id": st.get("output_file_id", ""),
                    "file_path": st.get("output_file_path", ""),
                    "proof": st.get("proof") or {},
                }
                if txt.strip() and not str(carried_data or "").strip():
                    last_good_text = txt
                if st.get("output_file_path"):
                    last_fid = str(st.get("output_file_id") or "")
                    last_fpath = str(st.get("output_file_path") or "")
            else:
                reason = str(note or f"Dilompati langsung ke Node #{target_idx + 1} ({dst['label']}) atas perintah user.")
                self._db.record_run_step(
                    run_id=run_id,
                    nd_id=nd_i["nd_id"],
                    node_type=nd_i["node_type"],
                    label=nd_i["label"],
                    status="skipped",
                    step_order=i + 1,
                    req_id=eff_req,
                    output_text=last_good_text if i == target_idx - 1 else "",
                    output_file_id=last_fid if i == target_idx - 1 else "",
                    output_file_path=last_fpath if i == target_idx - 1 else "",
                    proof={"kind": "user_skipped", "jump_to": dst["nd_id"], "reason": reason},
                    error="",
                    fix_hint="",
                )
                prior_results[nd_i["nd_id"]] = {
                    "skipped": False,
                    "user_skipped": True,
                    "text": last_good_text,
                    "file_id": last_fid,
                    "file_path": last_fpath,
                }

        done_cnt = sum(1 for i in range(target_idx) if ordered[i]["nd_id"] in prior_results)
        self._db.reopen_run_for_retry(
            run_id,
            from_nd_id=dst["nd_id"],
            total_nodes=len(ordered),
            completed_nodes=done_cnt,
            req_id=eff_req,
        )
        self._db.set_run_phase(run_id, "")
        self._db.log_conversation(
            category="automation",
            actor="xiaozhi",
            direction="in",
            title=f"Lompat ke Node #{target_idx + 1} ({dst['label']}) atas konfirmasi user",
            detail=str(note or f"Target: {dst['nd_id']}"),
            status="confirmed",
            req_id=eff_req,
            run_id=run_id,
            nd_id=dst["nd_id"],
        )
        res = self._execute_ordered_into_run(
            run_id=run_id,
            wf_id=run["wf_id"],
            wf_name=str(run.get("workflow_name") or wf.get("name") or ""),
            ordered=ordered,
            edges=wf.get("edges") or [],
            start_index=target_idx,
            prior_results=prior_results,
            req_id=eff_req,
            max_steps=0,
            defer_wa=False,
        )
        res["jumped_to"] = {"order": target_idx + 1, "nd_id": dst["nd_id"], "label": dst["label"]}
        return res

    def _execute_ordered_into_run(
        self,
        *,
        run_id: str,
        wf_id: str,
        ordered: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        start_index: int,
        prior_results: dict[str, dict[str, Any]],
        req_id: str,
        wf_name: str = "",
        max_steps: int = 0,
        defer_wa: bool = False,
    ) -> dict[str, Any]:
        incoming_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in edges:
            incoming_edges[e["target_nd_id"]].append(e)

        cancel_ev = threading.Event()
        with self._lock:
            self._cancel_flags[run_id] = cancel_ev

        t_all = time.perf_counter()
        results_by_node: dict[str, dict[str, Any]] = dict(prior_results)
        final_status = "success"
        final_error = ""
        final_fix_hint = ""
        last_summary = ""
        ask_user = ""
        next_nd_id = ""
        next_node_label = ""
        pending_wa_nd_id = ""
        needs_ai_wa_handoff = False
        run_phase = ""
        pending_plan_nd_id = ""
        has_byok_key = bool(str(self._db.get_setting("llm_api_key", "") or "").strip())
        executed_this_turn = 0
        completed_count = len([i for i in range(start_index) if ordered[i]["nd_id"] in results_by_node])

        try:
            for idx in range(start_index, len(ordered)):
                if max_steps > 0 and executed_this_turn >= max_steps:
                    nxt = ordered[idx]
                    final_status = "paused"
                    next_nd_id = nxt["nd_id"]
                    next_node_label = f"Node {idx + 1}/{len(ordered)}: {nxt['label']}"
                    ask_user = f"Selesai {completed_count}/{len(ordered)} node. Mau lanjut ke {next_node_label}?"
                    self._db.update_run_progress(
                        run_id,
                        current_nd_id=next_nd_id,
                        current_node_label=f"Dijeda sebelum {next_node_label}",
                        completed_nodes=completed_count,
                        total_nodes=len(ordered),
                    )
                    break

                node = ordered[idx]
                nid = node["nd_id"]
                ntype = node["node_type"]
                label = node["label"]
                prompt = clamp_prompt(node.get("prompt") or "")
                cfg = node.get("config") or {}
                step_order = idx + 1

                if cancel_ev.is_set():
                    self._db.record_run_step(
                        run_id=run_id, nd_id=nid, node_type=ntype, label=label,
                        status="skipped", step_order=step_order, req_id=req_id,
                        error="Dibatalkan pengguna.",
                        fix_hint="Klik 'Ulang dari Node Ini' saat siap melanjutkan.",
                    )
                    final_status = "cancelled"
                    continue

                self._db.update_run_progress(
                    run_id,
                    current_nd_id=nid,
                    current_node_label=f"Node {step_order}/{len(ordered)}: {label}",
                    completed_nodes=completed_count,
                    total_nodes=len(ordered),
                )
                self._db.record_run_step(
                    run_id=run_id,
                    nd_id=nid,
                    node_type=ntype,
                    label=label,
                    status="running",
                    step_order=step_order,
                    req_id=req_id,
                )

                # Gather upstream outputs strictly along MATCHING conditional edges
                in_edges = incoming_edges.get(nid, [])
                up_texts: list[str] = []
                up_file_id = ""
                up_file_path = ""
                if in_edges:
                    matched_edges = 0
                    for edge in in_edges:
                        prev = results_by_node.get(edge["source_nd_id"])
                        if not prev or prev.get("skipped"):
                            continue
                        mode = str(edge.get("condition_mode") or "always").lower()
                        val = str(edge.get("condition_value") or "").strip().lower()
                        prev_txt = str(prev.get("text") or "")
                        if mode == "contains" and val and val not in prev_txt.lower():
                            continue
                        if mode == "not_contains" and val and val in prev_txt.lower():
                            continue
                        matched_edges += 1
                        if prev_txt:
                            up_texts.append(prev_txt)
                        if prev.get("file_path"):
                            up_file_id = prev.get("file_id", "")
                            up_file_path = prev["file_path"]
                    if matched_edges == 0:
                        reason = "Kondisi panah (flow condition) tidak terpenuhi."
                        results_by_node[nid] = {"skipped": True, "text": ""}
                        self._db.record_run_step(
                            run_id=run_id,
                            nd_id=nid,
                            node_type=ntype,
                            label=label,
                            status="skipped",
                            step_order=step_order,
                            req_id=req_id,
                            proof={"kind": "condition_skipped", "reason": reason},
                            duration_ms=0,
                        )
                        completed_count += 1
                        continue
                upstream_combined = "\n\n---\n\n".join(up_texts).strip()

                # ORCHESTRATOR GATE 1: prompt/skill nodes without BYOK must NOT fabricate junk
                # (raw snapshot into PDF, etc.) — pause and require AI to understand the node first.
                if ntype in ("prompt", "skill") and not has_byok_key and prompt:
                    final_status = "paused"
                    run_phase = "needs_ai_plan"
                    pending_plan_nd_id = nid
                    next_nd_id = nid
                    next_node_label = f"Node {step_order}/{len(ordered)}: {label}"
                    ask_user = (
                        f"Node '{label}' butuh pemahaman AI dulu sebelum dikerjakan. "
                        f"Panggil automation.plan_node(run_id='{run_id}', nd_id='{nid}', goal=..., checklist=..., done_when=...) "
                        "lalu kerjakan & verifikasi lewat automation.confirm_node(verified=true, extracted_data=...)."
                    )
                    self._db.record_run_step(
                        run_id=run_id,
                        nd_id=nid,
                        node_type=ntype,
                        label=label,
                        status="paused",
                        step_order=step_order,
                        req_id=req_id,
                        proof={
                            "kind": f"{ntype}_needs_ai_plan",
                            "goal_status": "needs_ai_plan",
                            "phase": "needs_ai_plan",
                            "instruction": prompt,
                        },
                        error="Menunggu rencana (plan) AI untuk node ini.",
                        fix_hint="Panggil automation.plan_node(...), kerjakan lewat ego.*/konten nyata, lalu automation.confirm_node(verified=true, extracted_data=...).",
                    )
                    self._db.update_run_progress(
                        run_id,
                        current_nd_id=nid,
                        current_node_label=f"Menunggu pemahaman AI di Node {step_order}/{len(ordered)}: {label}",
                        completed_nodes=completed_count,
                        total_nodes=len(ordered),
                    )
                    self._db.set_run_phase(run_id, "needs_ai_plan")
                    self._db.log_conversation(
                        category="automation",
                        actor="engine",
                        direction="internal",
                        title=f"Node #{step_order} menunggu AI plan ({label})",
                        detail="BYOK kosong — engine tidak membuat konten dari snapshot mentah.",
                        status="pending",
                        req_id=req_id,
                        run_id=run_id,
                        nd_id=nid,
                    )
                    break

                # XiaoZhi MCP handoff: WA is ALWAYS deferred to AI when BYOK is empty
                # (no more prompt-text captions accidentally sent by the engine).
                if ntype == "wa" and (defer_wa or not has_byok_key):
                    final_status = "paused"
                    run_phase = "waiting_wa_report"
                    next_nd_id = nid
                    pending_wa_nd_id = nid
                    needs_ai_wa_handoff = True
                    next_node_label = f"Node {step_order}/{len(ordered)}: {label}"
                    ask_user = (
                        "Data sudah siap — susun jawaban rapi sesuai prompt tiap node yang sudah terverifikasi, "
                        f"lalu kirim ke WhatsApp dengan automation.send_wa(run_id='{run_id}', title='{wf_name or wf_id}', message=...)."
                    )
                    self._db.record_run_step(
                        run_id=run_id,
                        nd_id=nid,
                        node_type=ntype,
                        label=label,
                        status="paused",
                        step_order=step_order,
                        req_id=req_id,
                        proof={
                            "kind": "wa_pending_ai",
                            "goal_status": "waiting_wa_report",
                            "phase": "waiting_wa_report",
                            "instruction": prompt,
                        },
                        error="Menunggu laporan rapi dari AI sebelum dikirim ke WhatsApp.",
                        fix_hint="Panggil automation.send_wa(run_id=..., message=<laporan rapi>, file_id=...).",
                    )
                    self._db.update_run_progress(
                        run_id,
                        current_nd_id=nid,
                        current_node_label=f"Menunggu ringkasan AI untuk WA ({label})",
                        completed_nodes=completed_count,
                        total_nodes=len(ordered),
                    )
                    self._db.set_run_phase(run_id, "waiting_wa_report")
                    break

                t0 = time.perf_counter()
                try:
                    self_heal_tries = 0
                    while True:
                        try:
                            out = self._execute_node(
                                nd_id=nid,
                                node_type=ntype,
                                label=label,
                                skill=node.get("skill") or "",
                                config=cfg,
                                prompt=prompt,
                                upstream_text=upstream_combined,
                                upstream_file_id=up_file_id,
                                upstream_file_path=up_file_path,
                                req_id=req_id,
                                run_id=run_id,
                                wf_name=wf_name,
                            )
                            break
                        except Exception as inner_exc:
                            err_low = str(inner_exc).lower()
                            transient_hit = (
                                ntype != "url"
                                and self_heal_tries == 0
                                and any(k in err_low for k in ("timeout", "timed out", "temporarily", "econnreset", "network", "busy", "try again"))
                                and not any(perm in err_low for perm in ("whitelist", "belum terhubung", "kosong", "tidak ditemukan"))
                            )
                            if transient_hit:
                                self_heal_tries += 1
                                self._db.log_conversation(
                                    category="automation",
                                    actor="engine",
                                    direction="internal",
                                    title=f"[Self-Heal] Node #{step_order} ({label}) dicoba ulang otomatis",
                                    detail=str(inner_exc)[:300],
                                    status="warn",
                                    req_id=req_id,
                                    run_id=run_id,
                                    nd_id=nid,
                                )
                                time.sleep(0.5)
                                continue
                            raise
                    dur = int((time.perf_counter() - t0) * 1000)
                    blocker_kind = str(out.get("blocker") or "")
                    if blocker_kind:
                        blocker_msg = str(out.get("blocker_message") or out.get("summary") or f"Node '{label}' butuh tindakan lanjutan.")
                        blocker_hint = str(out.get("fix_hint") or suggest_fix_hint(ntype, blocker_msg))
                        results_by_node[nid] = out
                        final_status = "paused"
                        next_nd_id = nid
                        next_node_label = f"Node {step_order}/{len(ordered)}: {label}"
                        final_fix_hint = blocker_hint
                        attempts_cnt = len((out.get("proof") or {}).get("attempts") or [])
                        ask_user = (
                            f"{blocker_msg} (Sudah dicoba {attempts_cnt}× — alur dihentikan sebelum node berikutnya "
                            f"agar laporan salah tidak terkirim ke WhatsApp.)"
                            if attempts_cnt > 1
                            else f"{blocker_msg} (Alur dihentikan sebelum node berikutnya agar laporan salah tidak terkirim ke WhatsApp.)"
                        )
                        self._db.record_run_step(
                            run_id=run_id,
                            nd_id=nid,
                            node_type=ntype,
                            label=label,
                            status="paused",
                            step_order=step_order,
                            req_id=req_id,
                            output_text=out.get("text", ""),
                            proof=out.get("proof") or {},
                            error=blocker_msg,
                            fix_hint=blocker_hint,
                            duration_ms=dur,
                        )
                        self._db.update_run_progress(
                            run_id,
                            current_nd_id=nid,
                            current_node_label=f"Berhenti ({blocker_kind}) di Node {step_order}/{len(ordered)}: {label}",
                            completed_nodes=completed_count,
                            total_nodes=len(ordered),
                        )
                        self._db.log_tool(
                            f"automation.{ntype}",
                            status="error",
                            duration_ms=dur,
                            summary=f"{label} [{blocker_kind}, {attempts_cnt} percobaan]",
                            error=blocker_msg,
                            req_id=req_id,
                            run_id=run_id,
                        )
                        _record_automation_lesson(
                            self._vault_dir,
                            wf_name=wf_name or wf_id,
                            node_label=label,
                            error=blocker_msg,
                            fix_hint=blocker_hint,
                        )
                        break

                    # ORCHESTRATOR GATE 2: URL node opened the page, but prompt asks for real
                    # browser work (cari/cek/upload/...) — pause for AI plan+action+verification
                    # instead of auto-confirming it as "success".
                    if ntype == "url" and bool((out.get("proof") or {}).get("needs_browser_action")) and prompt:
                        final_status = "paused"
                        run_phase = "needs_ai_plan"
                        pending_plan_nd_id = nid
                        next_nd_id = nid
                        next_node_label = f"Node {step_order}/{len(ordered)}: {label}"
                        ask_user = (
                            f"Halaman sudah dibuka, tapi prompt node '{label}' butuh tindakan AI. "
                            f"Panggil automation.plan_node(run_id='{run_id}', nd_id='{nid}', goal=..., checklist=..., done_when=...), "
                            "kerjakan di space node lewat ego.* (read_text/extract/click/wait_for/upload_file/google_login), "
                            "lalu automation.confirm_node(verified=true, extracted_data=...)."
                        )
                        url_proof = dict(out.get("proof") or {})
                        url_proof["goal_status"] = "needs_ai_plan"
                        url_proof["phase"] = "needs_ai_plan"
                        url_proof["instruction"] = prompt
                        self._db.record_run_step(
                            run_id=run_id,
                            nd_id=nid,
                            node_type=ntype,
                            label=label,
                            status="paused",
                            step_order=step_order,
                            req_id=req_id,
                            output_text=str(out.get("text") or ""),
                            proof=url_proof,
                            error="Halaman terbuka, tetapi aksi sesuai prompt node belum dikerjakan dan belum diverifikasi.",
                            fix_hint="Panggil automation.plan_node lalu kerjakan via ego.* dan automation.confirm_node(verified=true, extracted_data=...).",
                            duration_ms=dur,
                        )
                        self._db.update_run_progress(
                            run_id,
                            current_nd_id=nid,
                            current_node_label=f"Menunggu pemahaman AI di Node {step_order}/{len(ordered)}: {label}",
                            completed_nodes=completed_count,
                            total_nodes=len(ordered),
                        )
                        self._db.set_run_phase(run_id, "needs_ai_plan")
                        self._db.log_conversation(
                            category="automation",
                            actor="engine",
                            direction="internal",
                            title=f"Node #{step_order} halaman siap — menunggu AI plan & aksi ({label})",
                            detail=str(out.get("summary") or ""),
                            status="pending",
                            req_id=req_id,
                            run_id=run_id,
                            nd_id=nid,
                        )
                        self._db.log_tool(
                            f"automation.{ntype}",
                            status="ok",
                            duration_ms=dur,
                            summary=f"{label}: halaman terbuka — menunggu aksi AI sesuai prompt",
                            req_id=req_id,
                            run_id=run_id,
                        )
                        break

                    results_by_node[nid] = out
                    completed_count += 1
                    executed_this_turn += 1
                    out_proof = dict(out.get("proof") or {})
                    if "confirmed" not in out_proof:
                        out_proof["confirmed"] = True
                    if "confirmed_by" not in out_proof:
                        out_proof["confirmed_by"] = "engine"
                    out["proof"] = out_proof
                    self._db.record_run_step(
                        run_id=run_id,
                        nd_id=nid,
                        node_type=ntype,
                        label=label,
                        status="success",
                        step_order=step_order,
                        req_id=req_id,
                        output_text=out.get("text", ""),
                        output_file_id=out.get("file_id", ""),
                        output_file_path=out.get("file_path", ""),
                        proof=out_proof,
                        duration_ms=dur,
                    )
                    self._db.log_conversation(
                        category="wa" if ntype == "wa" else "automation",
                        actor="engine",
                        direction="internal",
                        title=f"Node #{step_order} terkonfirmasi selesai ✓ ({label})",
                        detail=str(out.get("summary") or ""),
                        status="confirmed",
                        duration_ms=dur,
                        req_id=req_id,
                        run_id=run_id,
                        nd_id=nid,
                    )
                    self._db.update_run_progress(
                        run_id,
                        current_nd_id=nid,
                        current_node_label=f"Node {step_order}/{len(ordered)} selesai: {label}",
                        completed_nodes=completed_count,
                        total_nodes=len(ordered),
                    )
                    self._db.log_tool(
                        f"automation.{ntype}",
                        status="ok",
                        duration_ms=dur,
                        summary=f"{label}: {out.get('summary', '')}"[:200],
                        req_id=req_id,
                        run_id=run_id,
                    )
                    last_summary = out.get("summary") or f"{label} selesai"
                except Exception as exc:
                    dur = int((time.perf_counter() - t0) * 1000)
                    final_status = "error"
                    err_str = str(exc)
                    attempts = getattr(exc, "attempts", [])
                    att_note = f" (sudah dicoba {len(attempts)}×)" if attempts else ""
                    final_error = f"Node '{label}' gagal{att_note}: {err_str}"
                    final_fix_hint = suggest_fix_hint(ntype, err_str)
                    err_proof = {"kind": f"{ntype}_failed", "goal_status": "failed", "attempts": attempts} if attempts else {}
                    self._db.record_run_step(
                        run_id=run_id,
                        nd_id=nid,
                        node_type=ntype,
                        label=label,
                        status="error",
                        step_order=step_order,
                        req_id=req_id,
                        proof=err_proof,
                        error=err_str,
                        fix_hint=final_fix_hint,
                        duration_ms=dur,
                    )
                    self._db.update_run_progress(
                        run_id,
                        current_nd_id=nid,
                        current_node_label=f"Berhenti di Node {step_order}/{len(ordered)}: {label}",
                        completed_nodes=completed_count,
                        total_nodes=len(ordered),
                    )
                    self._db.log_tool(
                        f"automation.{ntype}",
                        status="error",
                        duration_ms=dur,
                        summary=label,
                        error=err_str,
                        req_id=req_id,
                        run_id=run_id,
                    )
                    _record_automation_lesson(
                        self._vault_dir,
                        wf_name=wf_name or wf_id,
                        node_label=label,
                        error=err_str,
                        fix_hint=final_fix_hint,
                    )
                    break
        finally:
            with self._lock:
                self._cancel_flags.pop(run_id, None)
            total_ms = int((time.perf_counter() - t_all) * 1000)
            self._db.finish_run(
                run_id,
                status=final_status,
                summary=ask_user or last_summary or final_error,
                error=final_error,
                fix_hint=final_fix_hint or ask_user,
                completed_nodes=completed_count,
                total_nodes=len(ordered),
                duration_ms=total_ms,
            )
            self._db.set_run_phase(run_id, run_phase if final_status == "paused" else "")

        run_detail = self._db.get_run(run_id)
        node_directives = [_safe_node_directive(n, idx) for idx, n in enumerate(ordered, start=1)]
        compliance: list[dict[str, Any]] = []
        needs_ai = False
        attempts_summary: list[dict[str, Any]] = []
        goal_status = "completed" if final_status == "success" else ("failed" if final_status == "error" else "paused")
        next_actions_for_ai: list[str] = []
        for s in (run_detail.get("steps") if run_detail else []) or []:
            nd_def = next((x for x in ordered if x["nd_id"] == s.get("nd_id")), None)
            nd_prompt = str((nd_def or {}).get("prompt") or "").strip()
            nd_cfg = _safe_node_directive(nd_def, int(s.get("step_order") or 0))["config"] if nd_def else {}
            proof = s.get("proof") or {}
            if proof.get("attempts"):
                attempts_summary.append({
                    "nd_id": s.get("nd_id", ""),
                    "label": s.get("label", ""),
                    "attempts": proof["attempts"],
                })
            if proof.get("goal_status") in ("needs_login", "captcha_blocked", "empty_page", "failed", "needs_ai_plan", "needs_ai_action", "waiting_wa_report", "needs_user_login"):
                goal_status = str(proof["goal_status"])
            if proof.get("needs_byok_llm"):
                needs_ai = True
            mode = (
                "byok_llm" if proof.get("kind") == "llm"
                else (str(proof.get("goal_status")) if proof.get("goal_status") in ("needs_login", "captcha_blocked", "empty_page", "failed", "needs_ai_plan", "needs_ai_action", "waiting_wa_report", "needs_user_login")
                      else ("needs_ai_without_byok" if proof.get("needs_byok_llm") else "applied"))
            )
            prev_limit = 2000 if s.get("status") == "success" else 500
            compliance.append({
                "nd_id": s.get("nd_id", ""),
                "label": s.get("label", ""),
                "node_type": s.get("node_type", ""),
                "prompt": nd_prompt,
                "config": nd_cfg,
                "status": s.get("status", ""),
                "mode": mode,
                "attempts": proof.get("attempts") or [],
                "extracted_preview": _clean_snapshot_text(str(s.get("output_text") or ""), prev_limit),
                **({"file_id": s.get("output_file_id"), "file_path": s.get("output_file_path")} if s.get("output_file_path") else {}),
            })

        if goal_status == "needs_login":
            next_actions_for_ai = [
                "Tab saat ini berhenti di halaman LOGIN. Jangan kirim halaman login ke WhatsApp!",
                "WAJIB patuhi `space` pada `node_directives[].config.space` — JANGAN bikin space baru! Cek dulu space & tab tersebut via ego.focus_space / ego.snapshot(scope='full_page') / ego.inspect_dom untuk melihat tombol 'Login dengan Google'.",
                "Jika aman & menggunakan sesi Google yang sudah login di profil node, klik lewat ego.act; jika meminta password/OTP/persetujuan user, hentikan dan beri tahu user secara jujur.",
                "Setelah berhasil masuk dan membaca isi halaman sesuai prompt, baru kirim laporan rapi lewat automation.send_wa(run_id=..., title=..., message=...).",
            ]
            ai_instruction = "Node berhenti di gerbang LOGIN — WAJIB bantu login di space yang diatur node (jangan bikin space baru) atau laporkan jujur ke user. DILARANG mengirim isi halaman login ke WhatsApp."
        elif goal_status == "captcha_blocked":
            next_actions_for_ai = [
                "Terdeteksi CAPTCHA/verifikasi manusia — DILARANG mencoba melewati CAPTCHA.",
                "Beri tahu user secara jujur untuk menyelesaikan CAPTCHA di Ego Lite (space sesuai node), lalu panggil automation.retry(run_id=...).",
            ]
            ai_instruction = "Terdeteksi CAPTCHA — beri tahu user dengan jujur untuk menyelesaikannya langsung di Ego Lite."
        elif goal_status == "empty_page":
            next_actions_for_ai = [
                "Halaman baru memuat judul tab tanpa isi teks. Cek ulang space yang diatur node (`node_directives[].config.space`) lewat ego.focus_space lalu ego.snapshot(scope='full_page') atau ego.inspect_dom — hindari membuka tab/space baru!",
                "Jika tetap kosong setelah dicoba, beri tahu user secara jujur apa yang sudah dicoba — jangan kirim pesan kosong/judul tab ke WhatsApp.",
            ]
            ai_instruction = "Isi halaman belum termuat setelah beberapa percobaan — cek ulang space node dengan ego.focus_space / ego.snapshot(scope='full_page') atau laporkan jujur ke user."
        elif goal_status == "failed":
            next_actions_for_ai = [
                "Periksa daftar 'attempts_summary' untuk melihat semua percobaan yang gagal.",
                "WAJIB cek dulu space yang diatur pada `node_directives[].config.space` lewat ego.focus_space(space=...) / ego.snapshot(space=...) — JANGAN bikin space baru dan hindari membuka tab baru kecuali tab lama benar-benar hang. Jika tetap gagal, beri tahu user jujur semua percobaan & penyebabnya.",
            ]
            ai_instruction = f"Node gagal setelah beberapa percobaan — cek ulang space node (jangan bikin space baru) lewat ego.* atau laporkan jujur ke user: {final_error}"
        elif goal_status == "needs_ai_plan":
            goal_status = "needs_ai_plan"
            next_actions_for_ai = [
                "PAHAMI DULU node ini: baca 'prompt' & 'config' lengkap pada 'pending_node_directive' (URL, space, profile_id/profile_label, skill, path) serta hasil node sebelumnya di 'upstream_data'.",
                f"Panggil automation.plan_node(run_id='{run_id}', nd_id='{next_nd_id}', goal=..., checklist=..., done_when=...) untuk menulis rencana singkat: tujuan node, langkah blusukan konkret, dan bukti selesai.",
                "Setelah plan tersimpan (phase needs_ai_action), KERJAKAN SAMPAI TUNTAS di `space` node memakai ego.* (ego.session_check, ego.secure_login / ego.google_login jika perlu login akun & password tersembunyi node, ego.click/extract/read_text/wait_for/inspect_dom/download/upload_file). JANGAN berhenti di beranda jika prompt meminta mencari/mengecek isi tugas atau catatan dosen!",
                "Verifikasi hasilnya benar-benar sesuai prompt, lalu panggil automation.confirm_node(run_id=..., nd_id=..., verified=true, extracted_data=<semua hasil nyata lengkap>, note=...). Jika belum sesuai panggil confirm_node(verified=false) atau automation.retry(from_node=...).",
                "JANGAN menganggap node selesai hanya karena halaman terbuka, dan JANGAN lanjut node lain sebelum node ini terverifikasi.",
            ]
            ai_instruction = (
                f"Node '{next_node_label or next_nd_id}' di-pause dengan phase needs_ai_plan. "
                "Patuhi SEMUA pengaturan node (space & profil Google), panggil automation.plan_node dulu, "
                "blusukan & kerjakan checklist lewat ego.*, verifikasi, lalu confirm_node(verified=true, extracted_data=...)."
            )
        elif goal_status == "needs_ai_action":
            next_actions_for_ai = [
                "Plan node ini sudah tersimpan — lanjut kerjakan checklist di `node_directives[].config.space` memakai ego.*.",
                "Verifikasi bukti nyata lalu panggil automation.confirm_node(run_id=..., nd_id=..., verified=true, extracted_data=..., note=...).",
                "Jika hasil belum sesuai: automation.confirm_node(verified=false, note=...) atau automation.retry(run_id=..., from_node=...) untuk mengulang node / node sebelumnya.",
            ]
            ai_instruction = "Node sedang di phase needs_ai_action — kerjakan plan, lalu verifikasi lewat confirm_node."
        elif needs_ai_wa_handoff or goal_status == "waiting_wa_report":
            goal_status = "waiting_wa_report"
            next_actions_for_ai = [
                "Baca semua prompt & config di 'node_directives' serta data nyata di 'prompt_compliance'.",
                "Jika prompt node meminta aksi lanjutan (mis. klik menu tugas / cek halaman lain), lakukan dulu di `space` yang tertera pada `node_directives[].config.space` — JANGAN bikin space baru dan hindari membuka tab baru!",
                f"Susun laporan rapi sesuai prompt (poin-poin singkat, JANGAN mengulang kalimat prompt) lalu kirim ke WhatsApp memakai automation.send_wa(run_id='{run_id}', title='{wf_name or wf_id}', message=..., file_id=...).",
            ]
            ai_instruction = (
                "BYOK opsional kosong — sekarang giliran kamu (XiaoZhi) mematuhi SEMUA prompt & config di 'node_directives'! "
                "Gunakan data nyata di 'extracted_preview' (atau lanjutkan navigasi via ego.* jika belum lengkap), lalu kirim laporan rapi "
                f"memakai automation.send_wa(run_id='{run_id}', title='{wf_name or wf_id}', message=...)."
            )
        elif needs_ai:
            ai_instruction = (
                "BYOK opsional kosong — silakan patuhi prompt & config tiap node pada 'node_directives' / 'prompt_compliance' "
                "memakai data nyata di 'extracted_preview' (jangan mengulang kalimat prompt mentah sebagai jawaban). "
                "Jika ingin mengirim laporan rapi ke WhatsApp, panggil automation.send_wa."
            )
        else:
            ai_instruction = ""
        pending_nid = pending_plan_nd_id or next_nd_id
        pending_directive = None
        for idx_d, nd_d in enumerate(ordered, start=1):
            if nd_d.get("nd_id") == pending_nid:
                pending_directive = _safe_node_directive(nd_d, idx_d)
                break
        upstream_data: list[dict[str, Any]] = []
        if final_status == "paused" and pending_nid:
            for s_up in (run_detail.get("steps") if run_detail else []) or []:
                if s_up.get("nd_id") == pending_nid:
                    break
                if s_up.get("status") == "success":
                    upstream_data.append({
                        "nd_id": s_up.get("nd_id", ""),
                        "label": s_up.get("label", ""),
                        "output_text": str(s_up.get("output_text") or "")[:3000],
                        "file_id": str(s_up.get("output_file_id") or ""),
                        "file_path": str(s_up.get("output_file_path") or ""),
                    })
        return {
            "status": final_status,
            "goal_status": goal_status,
            "phase": run_phase if final_status == "paused" else "",
            "run_id": run_id,
            "req_id": req_id,
            "error": final_error,
            "fix_hint": final_fix_hint,
            "node_directives": node_directives,
            "pending_nd_id": pending_nid if final_status == "paused" else "",
            "pending_node_directive": pending_directive if final_status == "paused" else None,
            "upstream_data": upstream_data if final_status == "paused" else [],
            "paths": {
                "output_dir": str(self._output_dir),
                "downloads_dir": str(Path.home() / "Downloads"),
            },
            "attempts_summary": attempts_summary,
            "prompt_compliance": compliance,
            "next_actions_for_ai": next_actions_for_ai,
            "ai_instruction": ai_instruction,
            "needs_ai_wa_handoff": needs_ai_wa_handoff,
            "pending_wa_nd_id": pending_wa_nd_id,
            "next_nd_id": next_nd_id,
            "next_node_label": next_node_label,
            "ask_user": ask_user,
            "run": run_detail,
        }

    def _execute_node(
        self,
        *,
        nd_id: str = "",
        node_type: str,
        label: str,
        skill: str,
        config: dict[str, Any],
        prompt: str,
        upstream_text: str,
        upstream_file_id: str,
        upstream_file_path: str,
        req_id: str,
        run_id: str,
        wf_name: str = "",
    ) -> dict[str, Any]:
        if node_type == "url":
            url = str(config.get("url") or "").strip()
            if not url and not prompt:
                raise ValueError("Node Browser/URL membutuhkan URL atau prompt.")
            target = url or prompt
            profile_id = str(config.get("profile_id") or "").strip()
            profile_label = str(config.get("profile_label") or "").strip()
            login_email = str(config.get("login_email") or "").strip()
            has_login_password = bool(config.get("has_login_password"))
            space_raw = str(config.get("space") or "").strip()
            space_locked_val = config.get("space_locked")
            strict_sp = (bool(space_locked_val) and bool(space_raw)) if space_locked_val is not None else bool(space_raw)
            base_space = space_raw or "xiaovox"
            bring_front = bool(config.get("bring_to_front", False))
            attempts: list[dict[str, Any]] = []
            res: dict[str, Any] | None = None
            last_err = ""

            def _same_host(u1: str, u2: str) -> bool:
                from urllib.parse import urlparse

                if not u1.startswith(("http://", "https://")) or not u2.startswith(("http://", "https://")):
                    return False
                h1 = (urlparse(u1).hostname or "").lower().removeprefix("www.")
                h2 = (urlparse(u2).hostname or "").lower().removeprefix("www.")
                return bool(h1 and h2 and h1 == h2)

            def _try_open(strategy: str, *, reuse_existing: bool, new_tab: bool) -> dict[str, Any] | None:
                nonlocal last_err
                kw: dict[str, Any] = {
                    "space": base_space,
                    "reuse_existing": reuse_existing,
                    "bring_to_front": bring_front,
                    "strict_space": strict_sp,
                }
                if new_tab:
                    kw["new_tab"] = True
                if profile_id:
                    kw["profile_id"] = profile_id
                ta = time.perf_counter()
                try:
                    out_r = asyncio.run(self._ego.open_url(target, **kw))
                    d_ms = int((time.perf_counter() - ta) * 1000)
                    if out_r.get("status") == "success":
                        attempts.append({
                            "attempt": len(attempts) + 1,
                            "strategy": strategy,
                            "space": str(out_r.get("space") or base_space),
                            "new_tab": new_tab,
                            "ok": True,
                            "duration_ms": d_ms,
                            "url": str(out_r.get("url") or target),
                            "text_chars": len(str(out_r.get("snapshot") or "")),
                        })
                        return out_r
                    last_err = str(out_r.get("message") or f"Ego Lite gagal membuka {target}")
                    attempts.append({
                        "attempt": len(attempts) + 1,
                        "strategy": strategy,
                        "space": base_space,
                        "new_tab": new_tab,
                        "ok": False,
                        "duration_ms": d_ms,
                        "error": last_err[:220],
                    })
                    return None
                except Exception as exc:
                    d_ms = int((time.perf_counter() - ta) * 1000)
                    last_err = str(exc)
                    attempts.append({
                        "attempt": len(attempts) + 1,
                        "strategy": strategy,
                        "space": base_space,
                        "new_tab": new_tab,
                        "ok": False,
                        "duration_ms": d_ms,
                        "error": last_err[:220],
                    })
                    return None

            def _try_focus_configured_space() -> dict[str, Any] | None:
                if not hasattr(self._ego, "focus_space"):
                    return None
                ta = time.perf_counter()
                try:
                    fp_r = asyncio.run(self._ego.focus_space(
                        base_space,
                        snapshot=True,
                        bring_to_front=bring_front,
                    ))
                    d_ms = int((time.perf_counter() - ta) * 1000)
                    fp_url = str(fp_r.get("url") or "")
                    fp_snap = str(fp_r.get("snapshot") or "")
                    fp_kind, _, _ = _detect_page_blocker(fp_url, str(fp_r.get("title") or ""), fp_snap, prompt)
                    ok_match = (
                        fp_r.get("status") == "success"
                        and bool(fp_snap.strip())
                        and fp_kind != "empty_page"
                        and (_same_host(fp_url, target) or not target.startswith(("http://", "https://")))
                    )
                    attempts.append({
                        "attempt": len(attempts) + 1,
                        "strategy": "check_configured_space",
                        "space": str(fp_r.get("space") or base_space),
                        "new_tab": False,
                        "ok": ok_match,
                        "duration_ms": d_ms,
                        "url": fp_url,
                        "text_chars": len(fp_snap),
                        **({} if ok_match else {"error": str(fp_r.get("message") or f"Tab di space '{base_space}' belum cocok/kosong ({fp_url or '-'})")[:220]}),
                    })
                    if ok_match:
                        fp_r["reused_existing"] = True
                        return fp_r
                    return None
                except Exception as exc:
                    attempts.append({
                        "attempt": len(attempts) + 1,
                        "strategy": "check_configured_space",
                        "space": base_space,
                        "new_tab": False,
                        "ok": False,
                        "duration_ms": int((time.perf_counter() - ta) * 1000),
                        "error": str(exc)[:220],
                    })
                    return None

            # Attempt 1: configured space & existing tab reuse (no new space, no new tab)
            res = _try_open("reuse_existing", reuse_existing=bool(config.get("reuse_existing", True)), new_tab=False)

            # Self-heal JS dialog blocker inside THAT same configured space
            if res is None and last_err and any(k in last_err.lower() for k in ("dialog", "acceptdialog", "dismissdialog", "blocked by an open")):
                if hasattr(self._ego, "dialog"):
                    ta_d = time.perf_counter()
                    try:
                        dlg_r = asyncio.run(self._ego.dialog(action="dismiss", space=base_space))
                        attempts.append({
                            "attempt": len(attempts) + 1,
                            "strategy": "self_heal_dismiss_dialog",
                            "space": base_space,
                            "new_tab": False,
                            "ok": dlg_r.get("status") == "success",
                            "duration_ms": int((time.perf_counter() - ta_d) * 1000),
                        })
                    except Exception:
                        pass
                    res = _try_open("self_heal_after_dialog", reuse_existing=True, new_tab=False)

            # Attempt 2: check THAT exact configured space first before opening any new tab!
            if res is None:
                res = _try_focus_configured_space()
                # Attempt 3 (last resort inside the SAME space): open a new tab if space check did not recover
                if res is None:
                    res = _try_open("new_tab_retry_same_space", reuse_existing=False, new_tab=True)
            else:
                b_kind, _, _ = _detect_page_blocker(str(res.get("url") or target), str(res.get("title") or ""), str(res.get("snapshot") or ""), prompt)
                if b_kind == "empty_page":
                    if hasattr(self._ego, "focus_space"):
                        fp_check = _try_focus_configured_space()
                        if fp_check is not None:
                            fp_kind, _, _ = _detect_page_blocker(str(fp_check.get("url") or target), str(fp_check.get("title") or ""), str(fp_check.get("snapshot") or ""), prompt)
                            if fp_kind != "empty_page":
                                res = fp_check
                                b_kind = fp_kind
                    if b_kind == "empty_page" and hasattr(self._ego, "snapshot"):
                        time.sleep(1.2)
                        ta = time.perf_counter()
                        try:
                            snap_r = asyncio.run(self._ego.snapshot(
                                space=str(res.get("space") or base_space),
                                page_label=str(res.get("page_label") or "p1"),
                                scope="full_page",
                            ))
                            d_ms = int((time.perf_counter() - ta) * 1000)
                            if snap_r.get("status") == "success" and str(snap_r.get("snapshot") or "").strip():
                                res["snapshot"] = snap_r["snapshot"]
                                if snap_r.get("url"):
                                    res["url"] = snap_r["url"]
                                if snap_r.get("title"):
                                    res["title"] = snap_r["title"]
                            attempts.append({
                                "attempt": len(attempts) + 1,
                                "strategy": "snapshot_full_page_wait",
                                "space": str(res.get("space") or base_space),
                                "new_tab": False,
                                "ok": snap_r.get("status") == "success",
                                "duration_ms": d_ms,
                                "url": str(res.get("url") or target),
                                "text_chars": len(str(res.get("snapshot") or "")),
                            })
                        except Exception as exc:
                            attempts.append({
                                "attempt": len(attempts) + 1,
                                "strategy": "snapshot_full_page_wait",
                                "space": str(res.get("space") or base_space),
                                "new_tab": False,
                                "ok": False,
                                "duration_ms": int((time.perf_counter() - ta) * 1000),
                                "error": str(exc)[:220],
                            })

            if res is None:
                raise _NodeAttemptError(last_err or f"Ego Lite gagal membuka {target}", attempts=attempts)

            final_url = str(res.get("url") or target)
            final_title = str(res.get("title") or target)
            snap = str(res.get("snapshot") or "")
            blocker_kind, blocker_msg, blocker_hint = _detect_page_blocker(final_url, final_title, snap, prompt)
            auto_login_used = False
            if (
                blocker_kind == "needs_login"
                and (login_email or has_login_password or profile_label)
                and hasattr(self._ego, "google_login")
            ):
                ta_login = time.perf_counter()
                try:
                    login_r = asyncio.run(
                        self._ego.google_login(
                            url="",
                            account=login_email or profile_label,
                            space=str(res.get("space") or base_space),
                            page_label=str(res.get("page_label") or "p1"),
                            nd_id=nd_id,
                        )
                    )
                    d_login_ms = int((time.perf_counter() - ta_login) * 1000)
                    attempts.append({
                        "attempt": len(attempts) + 1,
                        "strategy": "auto_node_login",
                        "space": str(res.get("space") or base_space),
                        "new_tab": False,
                        "ok": bool(login_r.get("logged_in")),
                        "used_saved_password": bool(login_r.get("used_saved_password")),
                        "duration_ms": d_login_ms,
                        "url": str(login_r.get("url") or final_url),
                        "state": str(login_r.get("state") or ""),
                    })
                    if login_r.get("logged_in"):
                        auto_login_used = True
                        if hasattr(self._ego, "snapshot"):
                            try:
                                snap_auth = asyncio.run(
                                    self._ego.snapshot(
                                        space=str(res.get("space") or base_space),
                                        page_label=str(res.get("page_label") or "p1"),
                                        scope="full_page",
                                    )
                                )
                                if snap_auth.get("status") == "success":
                                    snap = str(snap_auth.get("snapshot") or snap)
                                    final_url = str(snap_auth.get("url") or login_r.get("url") or final_url)
                                    final_title = str(snap_auth.get("title") or login_r.get("title") or final_title)
                            except Exception:
                                pass
                        final_url = str(login_r.get("url") or final_url)
                        final_title = str(login_r.get("title") or final_title)
                        blocker_kind, blocker_msg, blocker_hint = _detect_page_blocker(final_url, final_title, snap, prompt)
                    else:
                        if login_r.get("url"):
                            final_url = str(login_r["url"])
                        st_login = str(login_r.get("state") or "")
                        if st_login == "captcha_blocked":
                            blocker_kind = "captcha_blocked"
                            blocker_msg = str(login_r.get("message") or blocker_msg)
                            blocker_hint = "Selesaikan CAPTCHA langsung di jendela Ego Lite, lalu ulangi dari node ini."
                        elif st_login == "invalid_credentials":
                            blocker_msg = str(login_r.get("message") or blocker_msg)
                            blocker_hint = "Password tersimpan pada node ini ditolak situs — perbarui di Pengaturan Node lalu ulangi."
                        elif login_r.get("message"):
                            blocker_hint = str(login_r["message"])
                except Exception as exc:
                    attempts.append({
                        "attempt": len(attempts) + 1,
                        "strategy": "auto_node_login",
                        "space": str(res.get("space") or base_space),
                        "ok": False,
                        "duration_ms": int((time.perf_counter() - ta_login) * 1000),
                        "error": str(exc)[:220],
                    })

            needs_action = _prompt_needs_browser_action(prompt)
            acct_display = login_email or profile_label or profile_id
            text = (
                f"# {final_title}\n"
                f"URL: {final_url}\n"
                + (f"Akun/Profil: {acct_display}\n" if acct_display else "")
                + (f"Instruksi: {prompt}\n" if prompt else "")
                + f"\n{snap[:6000]}"
            )
            proof: dict[str, Any] = {
                "kind": "web",
                "url": final_url,
                "title": final_title,
                "space": res.get("space") or base_space,
                "profile_id": profile_id,
                "profile_label": profile_label,
                "login_email": login_email,
                "has_login_password": has_login_password,
                "auto_login_used": auto_login_used,
                "reused_existing": bool(res.get("reused_existing")),
                "text_chars": len(snap),
                "attempts": attempts,
                "needs_browser_action": needs_action,
            }
            if blocker_kind:
                proof["goal_status"] = blocker_kind
                return {
                    "blocker": blocker_kind,
                    "blocker_message": blocker_msg,
                    "fix_hint": blocker_hint,
                    "text": text,
                    "summary": f"{blocker_kind}: {final_url} ({len(attempts)} percobaan)",
                    "proof": proof,
                }
            proof["goal_status"] = "needs_browser_action" if needs_action else "completed"
            return {
                "text": text,
                "summary": f"Membuka {final_url}" + (" (tab reuse)" if res.get("reused_existing") else " (tab baru)") + (f" [{len(attempts)} percobaan]" if len(attempts) > 1 else ""),
                "proof": proof,
            }

        if node_type == "folder":
            raw_path = str(config.get("path") or "").strip()
            target_path = resolve_whitelisted_path(raw_path, self.allowed_roots())
            if target_path.is_file():
                ext = target_path.suffix.lower()
                if ext == ".pdf":
                    body = read_pdf_text(target_path, max_chars=7000)
                else:
                    body = target_path.read_text(encoding="utf-8", errors="replace")[:7000]
                return {
                    "text": f"# File: {target_path.name}\nPath: {target_path}\n\n{body}",
                    "file_path": str(target_path),
                    "summary": f"Membaca file {target_path.name}",
                    "proof": {
                        "kind": "file_read",
                        "path": str(target_path),
                        "size_bytes": int(target_path.stat().st_size),
                        "text_chars": len(body),
                    },
                }
            # Folder listing
            entries = sorted(target_path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:60]
            lines = [f"# Folder: {target_path}"]
            if prompt:
                lines.append(f"Instruksi: {prompt}")
            lines.append("")
            for item in entries:
                kind = "[DIR]" if item.is_dir() else f"[{item.stat().st_size:,} B]"
                lines.append(f"- {kind} {item.name}")
            return {
                "text": "\n".join(lines),
                "summary": f"Membaca {len(entries)} item di {target_path.name}",
                "proof": {
                    "kind": "folder_list",
                    "path": str(target_path),
                    "item_count": len(entries),
                },
            }

        if node_type == "prompt":
            if not prompt and not upstream_text:
                raise ValueError("Node Prompt kosong dan tidak ada input dari node sebelumnya.")
            api_key = str(self._db.get_setting("llm_api_key", "") or "").strip()
            base_url = str(self._db.get_setting("llm_base_url", "https://api.openai.com/v1") or "").strip()
            model = str(self._db.get_setting("llm_model", "gpt-4o-mini") or "").strip()
            cleaned_in = _clean_snapshot_text(upstream_text, 6000) or upstream_text
            if api_key:
                out_text = _call_byok_llm(prompt or "Ringkas data berikut.", cleaned_in, base_url=base_url, api_key=api_key, model=model)
                return {
                    "text": out_text,
                    "summary": f"Diolah LLM ({model}) sesuai prompt node",
                    "proof": {"kind": "llm", "model": model, "instruction": prompt, "output_chars": len(out_text)},
                }
            # Honest fallback without BYOK: forward cleaned data (NEVER echo raw instruction prompt as if it were the answer!)
            return {
                "text": cleaned_in or prompt,
                "summary": "Data bersih diteruskan — butuh API Key BYOK atau ringkasan AI MCP untuk menjalankan prompt",
                "proof": {"kind": "local_passthrough", "needs_byok_llm": True, "instruction": prompt, "output_chars": len(cleaned_in)},
            }

        if node_type == "skill":
            chosen = (skill or config.get("skill") or "/pdf").strip().lower()
            title = str(config.get("title") or label or "Output XiaoDesk").strip()
            filename = str(config.get("filename") or "").strip()
            cleaned_in = _clean_snapshot_text(upstream_text, 6000) or upstream_text
            content = cleaned_in or prompt or f"Dokumen otomatis dari node '{label}'."
            llm_used = False
            llm_err = ""
            api_key = str(self._db.get_setting("llm_api_key", "") or "").strip()
            if api_key and prompt and cleaned_in:
                base_url = str(self._db.get_setting("llm_base_url", "https://api.openai.com/v1") or "").strip()
                model = str(self._db.get_setting("llm_model", "gpt-4o-mini") or "").strip()
                try:
                    content = _call_byok_llm(prompt, cleaned_in, base_url=base_url, api_key=api_key, model=model)
                    llm_used = True
                except Exception as exc:
                    llm_err = str(exc)
            out_path = generate_document(
                chosen,
                content=content,
                output_dir=self._output_dir,
                title=title,
                filename=filename,
                prompt_note=prompt,
            )
            f_rec = self._db.upsert_file(
                out_path,
                category=skill_category(chosen),
                source_kind="skill",
                req_id=req_id,
                run_id=run_id,
                notes=prompt or title,
            )
            proof_doc: dict[str, Any] = {
                "kind": "llm" if llm_used else "document",
                "skill": chosen,
                "file_id": f_rec["file_id"],
                "file_name": out_path.name,
                "path": str(out_path),
                "size_bytes": int(f_rec.get("size_bytes") or 0),
                "instruction": prompt,
                "needs_byok_llm": bool(not api_key and prompt and cleaned_in),
            }
            if llm_err:
                proof_doc["llm_error"] = llm_err
            return {
                "text": content,
                "file_id": f_rec["file_id"],
                "file_path": str(out_path),
                "summary": f"Dibuat {chosen}: {out_path.name} ({f_rec['file_id']})" + (f" [LLM error: {llm_err[:60]}]" if llm_err else ""),
                "proof": proof_doc,
            }

        if node_type == "wa":
            import re as _re

            api_key = str(self._db.get_setting("llm_api_key", "") or "").strip()
            base_url = str(self._db.get_setting("llm_base_url", "https://api.openai.com/v1") or "").strip()
            model = str(self._db.get_setting("llm_model", "gpt-4o-mini") or "").strip()
            cleaned_up = _clean_snapshot_text(upstream_text, 6000)
            url_m = _re.search(r"https?://\S+", upstream_text or "")
            src_url = url_m.group(0).rstrip(".,)") if url_m else ""
            attach_name = Path(upstream_file_path).name if upstream_file_path else ""
            used_llm = False
            needs_byok = bool(prompt and cleaned_up and not api_key)
            if api_key and prompt and cleaned_up:
                llm_body = _call_byok_llm(
                    prompt,
                    cleaned_up,
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    system_prompt=(
                        "Kamu menulis pesan WhatsApp hasil otomasi XiaoDesk. Patuhi instruksi node secara tepat "
                        "berdasarkan data masukan. Jangan pernah mengulang kalimat instruksi; langsung tulis "
                        "ringkasan/jawaban nyata yang rapi dengan poin-poin singkat (• ...) dalam Bahasa Indonesia "
                        "(maksimal 900 karakter)."
                    ),
                )
                caption = format_wa_report(
                    llm_body,
                    title="Laporan XiaoDesk",
                    workflow_name=wf_name,
                    source_url=src_url,
                    file_name=attach_name,
                )
                used_llm = True
            elif cleaned_up:
                # Never echo raw instruction prompt; use real extracted data as caption body!
                caption = format_wa_report(
                    cleaned_up,
                    title="Laporan XiaoDesk",
                    workflow_name=wf_name,
                    source_url=src_url,
                    file_name=attach_name,
                )
            elif upstream_file_path:
                caption = format_wa_report(
                    "Lampiran hasil otomasi siap dibuka.",
                    title="Laporan XiaoDesk",
                    workflow_name=wf_name,
                    source_url=src_url,
                    file_name=attach_name,
                )
            else:
                caption = format_wa_report(
                    "Otomasi selesai dijalankan.",
                    title="Laporan XiaoDesk",
                    workflow_name=wf_name,
                )
            # Readiness gate: check 'dish is cooked' before serving to WhatsApp (applies with attachment too)!
            wa_ok, wa_reasons = validate_wa_readiness(
                cleaned_up,
                file_path=upstream_file_path,
                node_prompt=prompt,
            )
            if not wa_ok:
                reason_txt = "; ".join(wa_reasons)
                self._db.log_conversation(
                    category="wa",
                    actor="engine",
                    direction="internal",
                    title="Pengiriman WhatsApp ditahan (belum siap disajikan)",
                    detail=reason_txt,
                    status="warn",
                    req_id=req_id,
                    run_id=run_id,
                )
                return {
                    "blocker": "wa_not_ready",
                    "blocker_message": f"WhatsApp ditahan karena isi laporan belum siap dikirim: {reason_txt}",
                    "fix_hint": "Pastikan node sebelumnya menghasilkan data nyata yang sudah sesuai prompt (bukan halaman login/mentahan), lalu ulangi dari node ini atau kirim lewat automation.send_wa.",
                    "text": caption,
                    "summary": "WA ditahan (belum siap disajikan)",
                    "proof": {"kind": "wa_blocked", "goal_status": "wa_not_ready", "reasons": wa_reasons, "confirmed": False},
                }
            res = self._wa.send_output(
                caption=caption,
                file_path=upstream_file_path,
                file_id=upstream_file_id,
                req_id=req_id,
                run_id=run_id,
            )
            if res.get("status") != "success":
                raise RuntimeError(res.get("message") or "Gagal mengirim ke WhatsApp.")
            return {
                "text": caption,
                "file_id": upstream_file_id,
                "file_path": upstream_file_path,
                "summary": f"Terkirim ke WA ({res.get('wa_id')})" + (" [BYOK LLM]" if used_llm else (" [format rapi]" if needs_byok else "")),
                "proof": {
                    "kind": "llm" if used_llm else "whatsapp",
                    "wa_id": res.get("wa_id", ""),
                    "phone": res.get("phone", ""),
                    "file_id": upstream_file_id,
                    "instruction": prompt,
                    "needs_byok_llm": needs_byok,
                },
            }

        raise ValueError(f"Tipe node tidak didukung: {node_type}")
