"""Dedicated Async AI Executor for XiaoDesk Automation ONLY.

Lets Xiaozhi act like a human sending a prompt: when Xiaozhi triggers an Automation,
this executor delegates the multi-step reasoning/execution to either:
  1) Official Antigravity CLI (`agy -p`) in headless mode (ToS-compliant, zero OAuth proxy)
  2) User-configured OpenAI-compatible API (BYOK: Gemini Free, Groq, OpenRouter, Ollama, OpenAI)

Runs asynchronously in a background thread keyed by `run_id` with an anti-loop
polling guard (`max_consecutive_polls = 3`) so Xiaozhi NEVER times out or hits
the >11 consecutive tool-call limit.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any


_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_POLL_TRACKER: dict[str, list[float]] = {}

MAX_CONSECUTIVE_POLLS = 3
POLL_WINDOW_SECONDS = 90.0


def detect_antigravity_cli() -> dict[str, Any]:
    """Detect official Antigravity CLI (`agy` / `agy.exe`) on the machine."""
    found = shutil.which("agy")
    if not found:
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "antigravity" / "bin" / "agy.exe",
            Path(os.environ.get("USERPROFILE", "")) / ".local" / "bin" / "agy.exe",
        ]
        for c in candidates:
            if c.is_file():
                found = str(c)
                break
    return {"installed": bool(found), "path": found or ""}


def resolve_automation_executor(db: Any) -> dict[str, Any]:
    """Determine which Automation-only AI executor is active from settings."""
    mode = str(db.get_setting("automation_ai_mode", "auto") or "auto").strip().lower()
    agy = detect_antigravity_cli()
    llm_url = str(db.get_setting("llm_base_url", "") or "").strip()
    llm_model = str(db.get_setting("llm_model", "") or "").strip()
    llm_key = str(db.get_setting("llm_api_key", "") or "").strip()
    has_openai = bool(llm_url and llm_model and (llm_key or "localhost" in llm_url or "127.0.0.1" in llm_url))

    if mode == "off":
        active = "off"
    elif mode == "antigravity_cli":
        active = "antigravity_cli" if agy["installed"] else "off"
    elif mode == "openai_api":
        active = "openai_api" if has_openai else "off"
    else:  # auto
        if agy["installed"]:
            active = "antigravity_cli"
        elif has_openai:
            active = "openai_api"
        else:
            active = "off"

    return {
        "mode": mode,
        "active": active,
        "agy_installed": agy["installed"],
        "agy_path": agy["path"],
        "openai_ready": has_openai,
        "llm_base_url": llm_url,
        "llm_model": llm_model,
    }


def build_automation_context_prompt(
    wf: dict[str, Any],
    run: dict[str, Any] | None,
    *,
    mode: str,
    user_note: str = "",
) -> str:
    """Build a structured context packet so Antigravity/OpenAI understands every node & state."""
    nodes = wf.get("nodes") or []
    steps = (run or {}).get("steps") or []
    step_by_nd = {str(s.get("nd_id") or ""): s for s in steps}

    lines = [
        f"Anda adalah Eksekutor Automation XiaoDesk untuk workflow: {wf.get('name', '')} (wf_id={wf.get('wf_id', '')}).",
        f"Run ID: {(run or {}).get('run_id', '(baru)')} | Mode: {mode} ({'Lanjutkan/Perbaiki run terakhir tanpa membuat run baru' if mode == 'resume' else 'Mulai tugas baru dari Node 1'}).",
    ]
    if user_note:
        lines.append(f"Catatan tambahan pengguna: {user_note}")
    lines.append("\nDaftar Node & Status Terkini:")
    for i, n in enumerate(nodes, start=1):
        nid = str(n.get("nd_id") or "")
        st = step_by_nd.get(nid, {})
        st_name = st.get("status") or "pending"
        cfg = {k: v for k, v in (n.get("config") or {}).items() if k not in ("api_key", "token", "password", "secret", "enc_password")}
        lines.append(f"{i}. [{st_name.upper()}] {n.get('label', nid)} (type={n.get('node_type')}, nd_id={nid})")
        lines.append(f"   Prompt node: {str(n.get('prompt') or '').strip()}")
        if cfg:
            lines.append(f"   Config: {json.dumps(cfg, ensure_ascii=False)}")
        if st.get("output_text"):
            lines.append(f"   Output tersimpan: {str(st['output_text'])[:400]}")
        if st.get("error"):
            lines.append(f"   Error sebelumnya: {st['error']}")
    lines.append(
        "\nInstruksi Eksekusi:\n"
        "- Jika mode='resume', lewati node yang sudah COMPLETED dan langsung selesaikan/perbaiki mulai dari node yang belum selesai atau error.\n"
        "- Jika mode='new', kerjakan berurutan dari Node 1 sampai selesai.\n"
        "- Gunakan MCP tools XiaoDesk bila tersedia (ego.*, automation.*, files.*).\n"
        "- Kembalikan ringkasan hasil akhir yang jelas, ringkas, dan terverifikasi dalam Bahasa Indonesia."
    )
    return "\n".join(lines)


def _run_agy_cli(agy_path: str, prompt: str, timeout_s: int = 240) -> tuple[bool, str]:
    """Execute official Antigravity CLI in headless mode (`agy -p`)."""
    try:
        proc = subprocess.run(
            [agy_path, "-p", prompt],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode == 0 and out:
            return True, out
        return False, err or out or f"Antigravity CLI selesai dengan kode {proc.returncode}."
    except subprocess.TimeoutExpired:
        return False, f"Antigravity CLI melebihi batas waktu {timeout_s} detik."
    except Exception as exc:
        return False, f"Gagal menjalankan Antigravity CLI: {exc}"


def _run_openai_compatible(base_url: str, model: str, api_key: str, prompt: str, timeout_s: int = 120) -> tuple[bool, str]:
    """Execute Automation reasoning via user-configured OpenAI-compatible API."""
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Anda adalah Eksekutor Automation XiaoDesk. Jawab ringkas, akurat, dan terstruktur dalam Bahasa Indonesia."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        choices = data.get("choices") or []
        content = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        if content:
            return True, content
        return False, "API mengembalikan respons kosong."
    except Exception as exc:
        return False, f"Gagal memanggil API OpenAI-compatible: {exc}"


def start_delegated_automation(
    db: Any,
    wf: dict[str, Any],
    run_id: str,
    *,
    mode: str = "new",
    user_note: str = "",
) -> dict[str, Any]:
    """Launch Automation AI Executor asynchronously in background thread & return immediately."""
    cfg = resolve_automation_executor(db)
    active = cfg["active"]
    if active == "off":
        return {"delegated": False, "reason": "Eksekutor AI Automation belum aktif."}

    run = db.get_run(run_id) if run_id else None
    prompt = build_automation_context_prompt(wf, run, mode=mode, user_note=user_note)
    llm_key = str(db.get_setting("llm_api_key", "") or "").strip() if active == "openai_api" else ""

    now = time.time()
    job = {
        "run_id": run_id,
        "wf_id": wf.get("wf_id", ""),
        "workflow_name": wf.get("name", ""),
        "mode": mode,
        "executor": active,
        "status": "running",
        "started_at": now,
        "finished_at": 0.0,
        "result_text": "",
        "error": "",
    }
    with _JOBS_LOCK:
        _JOBS[run_id] = job
        _POLL_TRACKER.pop(run_id, None)

    def _worker():
        if active == "antigravity_cli":
            ok, out = _run_agy_cli(cfg["agy_path"], prompt)
        else:
            ok, out = _run_openai_compatible(cfg["llm_base_url"], cfg["llm_model"], llm_key, prompt)
        with _JOBS_LOCK:
            j = _JOBS.get(run_id)
            if j:
                j["finished_at"] = time.time()
                j["status"] = "completed" if ok else "error"
                if ok:
                    j["result_text"] = out[:4000]
                else:
                    j["error"] = out[:1000]
        try:
            db.add_activity(
                req_id=run_id,
                category="automation_ai",
                action=f"{active}:{mode}",
                status="success" if ok else "error",
                summary=f"[{wf.get('name', '')}] {(out or '')[:220]}",
                details={"run_id": run_id, "executor": active, "mode": mode, "output": out[:2000]},
            )
        except Exception:
            pass

    threading.Thread(target=_worker, name=f"auto-ai-{run_id[:10]}", daemon=True).start()
    return {
        "delegated": True,
        "status": "delegated_running",
        "run_id": run_id,
        "mode": mode,
        "executor": active,
        "workflow_name": wf.get("name", ""),
        "stop_polling": True,
        "ai_instruction": (
            f"Automation '{wf.get('name', '')}' (run_id={run_id}, mode={mode}) sudah diserahkan ke "
            f"Eksekutor AI ({active}) di latar belakang agar tidak timeout. "
            "Sampaikan langsung ke pengguna bahwa tugas sedang dikerjakan oleh AI eksekutor di latar belakang, "
            "dan pengguna bisa mengatakan 'cek status automation' beberapa saat lagi. JANGAN polling terus-menerus."
        ),
    }


def get_delegated_status(run_id: str) -> dict[str, Any] | None:
    """Return status of a delegated Automation AI job with anti-loop polling guard."""
    with _JOBS_LOCK:
        job = dict(_JOBS.get(run_id) or {})
    if not job:
        return None

    now = time.time()
    elapsed = round((job["finished_at"] or now) - job["started_at"], 1)
    if job["status"] == "running":
        with _JOBS_LOCK:
            hist = [t for t in _POLL_TRACKER.get(run_id, []) if now - t <= POLL_WINDOW_SECONDS]
            hist.append(now)
            _POLL_TRACKER[run_id] = hist
            poll_count = len(hist)
        stop = poll_count >= MAX_CONSECUTIVE_POLLS
        return {
            "run_id": run_id,
            "executor": job["executor"],
            "mode": job["mode"],
            "status": "running",
            "elapsed_seconds": elapsed,
            "poll_count": poll_count,
            "stop_polling": stop,
            "ai_instruction": (
                "STOP POLLING SEKARANG! Proses AI eksekutor masih berjalan di latar belakang. "
                f"Sudah berjalan {elapsed} detik. Beri tahu pengguna progresnya dan tunggu perintah lanjutan."
                if stop
                else f"Proses AI eksekutor masih berjalan ({elapsed} detik). Sampaikan singkat ke pengguna."
            ),
        }

    return {
        "run_id": run_id,
        "executor": job["executor"],
        "mode": job["mode"],
        "status": job["status"],
        "elapsed_seconds": elapsed,
        "stop_polling": True,
        "result_text": job.get("result_text", ""),
        "error": job.get("error", ""),
    }
