"""Dedicated Async AI Executor for XiaoDesk Automation ONLY.

Lets Xiaozhi act like a human sending a prompt: when Xiaozhi triggers an Automation,
this executor delegates multi-step reasoning/execution in the background to:
  1) Official Antigravity CLI (`agy -p`) in headless mode (ToS-compliant, zero OAuth proxy)
  2) OpenCode CLI (`opencode run`) with custom providers & native MCP support
  3) User-configured OpenAI-compatible API (BYOK: Gemini Free, Groq, OpenRouter, Ollama, OpenAI)

Features:
- Async background execution keyed by `run_id` (< 1s response to Xiaozhi -> zero timeout)
- Live subprocess tracking (`Popen`) so `stop_delegated_automation()` can kill active jobs cleanly
- Durable `run_id`: `mode="resume"` continues/revises the same `run_id` without new history;
  `mode="new"` starts fresh from Node 1
- Anti-loop polling guard (`MAX_CONSECUTIVE_POLLS = 3`) preventing >11 consecutive tool calls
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
_ACTIVE_PROCS: dict[str, subprocess.Popen[Any]] = {}
_CANCEL_EVENTS: dict[str, threading.Event] = {}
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


def detect_opencode_cli() -> dict[str, Any]:
    """Detect OpenCode CLI (`opencode` / `opencode.exe` / `opencode.cmd`) on the machine."""
    found = shutil.which("opencode")
    if not found:
        candidates = [
            Path(os.environ.get("APPDATA", "")) / "npm" / "opencode.cmd",
            Path(os.environ.get("LOCALAPPDATA", "")) / "opencode" / "bin" / "opencode.exe",
            Path(os.environ.get("USERPROFILE", "")) / ".opencode" / "bin" / "opencode.exe",
            Path(os.environ.get("USERPROFILE", "")) / "scoop" / "shims" / "opencode.exe",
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
    oc = detect_opencode_cli()
    llm_url = str(db.get_setting("llm_base_url", "") or "").strip()
    llm_model = str(db.get_setting("llm_model", "") or "").strip()
    llm_key = str(db.get_setting("llm_api_key", "") or "").strip()
    has_openai = bool(llm_url and llm_model and (llm_key or "localhost" in llm_url or "127.0.0.1" in llm_url))

    if mode == "off":
        active = "off"
    elif mode == "antigravity_cli":
        active = "antigravity_cli" if agy["installed"] else "off"
    elif mode == "opencode_cli":
        active = "opencode_cli" if oc["installed"] else "off"
    elif mode == "openai_api":
        active = "openai_api" if has_openai else "off"
    else:  # auto
        if agy["installed"]:
            active = "antigravity_cli"
        elif oc["installed"]:
            active = "opencode_cli"
        elif has_openai:
            active = "openai_api"
        else:
            active = "off"

    return {
        "mode": mode,
        "active": active,
        "agy_installed": agy["installed"],
        "agy_path": agy["path"],
        "opencode_installed": oc["installed"],
        "opencode_path": oc["path"],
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
    """Build a structured context packet so Antigravity/OpenCode/OpenAI understands every node & state."""
    nodes = wf.get("nodes") or []
    steps = (run or {}).get("steps") or []
    step_by_nd = {str(s.get("nd_id") or ""): s for s in steps}

    lines = [
        f"Anda adalah AI Worker Eksekutor Automation XiaoDesk untuk workflow: {wf.get('name', '')} (wf_id={wf.get('wf_id', '')}).",
        f"Run ID: {(run or {}).get('run_id', '(baru)')} | Mode: {mode} ({'Lanjutkan/Revisi run terakhir tanpa membuat run baru' if mode == 'resume' else 'Mulai tugas baru dari Node 1'}).",
    ]
    if user_note:
        lines.append(f"Instruksi / Revisi tambahan dari pengguna (via Xiaozhi): {user_note}")
    lines.append("\nDaftar Node, Pengaturan & Status Terkini:")
    for i, n in enumerate(nodes, start=1):
        nid = str(n.get("nd_id") or "")
        st = step_by_nd.get(nid, {})
        st_name = st.get("status") or "pending"
        cfg = {k: v for k, v in (n.get("config") or {}).items() if k not in ("api_key", "token", "password", "secret", "enc_password")}
        lines.append(f"{i}. [{st_name.upper()}] {n.get('label', nid)} (type={n.get('node_type')}, nd_id={nid})")
        lines.append(f"   Prompt & aturan node: {str(n.get('prompt') or '').strip()}")
        if cfg:
            lines.append(f"   Pengaturan node: {json.dumps(cfg, ensure_ascii=False)}")
        if st.get("output_text"):
            lines.append(f"   Output tersimpan: {str(st['output_text'])[:400]}")
        if st.get("error"):
            lines.append(f"   Error sebelumnya: {st['error']}")
    lines.append(
        "\nJembatan CLI Bawaan XiaoDesk (NOL SETUP — langsung bisa dipakai dari terminal tanpa setup MCP):\n"
        f'  python "{Path(__file__).resolve().parents[2] / "main.py"}" tool <nama_tool> --json \'<json_args>\'\n'
        "Contoh tool penting:\n"
        "  - list                     : lihat semua tool XiaoDesk yang tersedia\n"
        "  - automation.status        : cek posisi & status node terbaru\n"
        "  - automation.plan_node     : kirim rencana pemahaman node (run_id, nd_id, goal, checklist, done_when)\n"
        "  - ego.open / ego.snapshot / ego.act / ego.batch : kendalikan browser Ego Lite (sudah login akun user)\n"
        "  - automation.confirm_node  : hijaukan node di UI XiaoDesk setelah selesai (run_id, nd_id, verified=true, extracted_data)\n"
        "  - automation.send_wa       : kirim laporan akhir ke WhatsApp user bila diminta node\n"
        "\nAturan Eksekusi:\n"
        "- Pahami setiap node beserta pengaturan & aturannya secara menyeluruh.\n"
        "- Jika mode='resume', lewati node yang sudah COMPLETED dan langsung selesaikan/revisi mulai dari node yang belum selesai atau error.\n"
        "- Jika mode='new', kerjakan berurutan dari Node 1 sampai node terakhir.\n"
        "- Gunakan Jembatan CLI di atas (atau MCP XiaoDesk jika aktif) untuk menggerakkan Ego Lite, menghijaukan node, dan mengirim WhatsApp.\n"
        "- Kembalikan ringkasan hasil akhir yang jelas, ringkas, dan terverifikasi dalam Bahasa Indonesia."
    )
    return "\n".join(lines)


def _run_cli_process(
    run_id: str,
    cmd: list[str],
    cancel_ev: threading.Event,
    *,
    label: str,
    timeout_s: int = 240,
) -> tuple[str, str]:
    """Run an external CLI (`agy -p` or `opencode run`) via Popen with real stop/cancel support."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        return "error", f"Gagal menjalankan {label}: {exc}"

    with _JOBS_LOCK:
        _ACTIVE_PROCS[run_id] = proc
    try:
        deadline = time.time() + timeout_s
        while proc.poll() is None:
            if cancel_ev.is_set():
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                return "stopped", f"Eksekusi {label} dihentikan atas permintaan pengguna."
            if time.time() > deadline:
                try:
                    proc.kill()
                except Exception:
                    pass
                return "error", f"{label} melebihi batas waktu {timeout_s} detik."
            time.sleep(0.25)

        out, err = proc.communicate(timeout=5)
        out_s = (out or "").strip()
        err_s = (err or "").strip()
        if cancel_ev.is_set():
            return "stopped", f"Eksekusi {label} dihentikan atas permintaan pengguna."
        if proc.returncode == 0 and out_s:
            return "completed", out_s
        return "error", err_s or out_s or f"{label} selesai dengan kode {proc.returncode}."
    finally:
        with _JOBS_LOCK:
            _ACTIVE_PROCS.pop(run_id, None)


def _run_openai_compatible(
    base_url: str,
    model: str,
    api_key: str,
    prompt: str,
    cancel_ev: threading.Event,
    timeout_s: int = 120,
) -> tuple[str, str]:
    """Execute Automation reasoning via user-configured OpenAI-compatible API."""
    if cancel_ev.is_set():
        return "stopped", "Eksekusi dibatalkan sebelum dimulai."
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Anda adalah AI Worker Eksekutor Automation XiaoDesk. Jawab ringkas, akurat, dan terstruktur dalam Bahasa Indonesia."},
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
        if cancel_ev.is_set():
            return "stopped", "Eksekusi dihentikan atas permintaan pengguna."
        choices = data.get("choices") or []
        content = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        if content:
            return "completed", content
        return "error", "API mengembalikan respons kosong."
    except Exception as exc:
        if cancel_ev.is_set():
            return "stopped", "Eksekusi dihentikan atas permintaan pengguna."
        return "error", f"Gagal memanggil API OpenAI-compatible: {exc}"


def start_delegated_automation(
    db: Any,
    wf: dict[str, Any],
    run_id: str,
    *,
    mode: str = "new",
    user_note: str = "",
) -> dict[str, Any]:
    """Launch Automation AI Worker asynchronously in background thread & return immediately."""
    cfg = resolve_automation_executor(db)
    active = cfg["active"]
    if active == "off":
        return {"delegated": False, "reason": "Eksekutor AI Automation belum aktif."}

    # If the same run_id already has a live process, stop it cleanly before resuming/revising
    stop_delegated_automation(run_id, quiet=True)

    run = db.get_run(run_id) if run_id else None
    prompt = build_automation_context_prompt(wf, run, mode=mode, user_note=user_note)
    llm_key = str(db.get_setting("llm_api_key", "") or "").strip() if active == "openai_api" else ""

    cancel_ev = threading.Event()
    now = time.time()
    job = {
        "run_id": run_id,
        "wf_id": wf.get("wf_id", ""),
        "workflow_name": wf.get("name", ""),
        "mode": mode,
        "user_note": user_note,
        "executor": active,
        "status": "running",
        "started_at": now,
        "finished_at": 0.0,
        "result_text": "",
        "error": "",
    }
    with _JOBS_LOCK:
        _JOBS[run_id] = job
        _CANCEL_EVENTS[run_id] = cancel_ev
        _POLL_TRACKER.pop(run_id, None)

    def _worker():
        if active == "antigravity_cli":
            status, out = _run_cli_process(run_id, [cfg["agy_path"], "-p", prompt], cancel_ev, label="Antigravity CLI")
        elif active == "opencode_cli":
            status, out = _run_cli_process(run_id, [cfg["opencode_path"], "run", prompt], cancel_ev, label="OpenCode CLI")
        else:
            status, out = _run_openai_compatible(cfg["llm_base_url"], cfg["llm_model"], llm_key, prompt, cancel_ev)

        with _JOBS_LOCK:
            j = _JOBS.get(run_id)
            if j:
                j["finished_at"] = time.time()
                j["status"] = status
                if status == "completed":
                    j["result_text"] = out[:4000]
                else:
                    j["error"] = out[:1000]
            _CANCEL_EVENTS.pop(run_id, None)

        try:
            db.add_activity(
                req_id=run_id,
                category="automation_ai",
                action=f"{active}:{mode}",
                status="success" if status == "completed" else status,
                summary=f"[{wf.get('name', '')}] {(out or '')[:220]}",
                details={"run_id": run_id, "executor": active, "mode": mode, "user_note": user_note, "output": out[:2000]},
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
            f"AI Worker ({active}) di latar belakang agar tidak timeout. "
            "Sampaikan langsung ke pengguna bahwa tugas sedang dikerjakan oleh AI Worker; pengguna bisa menanyakan "
            "'cek status', meminta 'hentikan' (automation.stop), atau meminta 'revisi/lanjutkan' nanti. JANGAN polling terus-menerus."
        ),
    }


def get_latest_delegated_run_id(wf_id: str) -> str:
    """Return the most recent delegated run_id for a workflow so mode='resume' reuses the same run_id."""
    target_wf = str(wf_id or "").strip()
    if not target_wf:
        return ""
    with _JOBS_LOCK:
        matches = [j for j in _JOBS.values() if str(j.get("wf_id") or "") == target_wf]
        if not matches:
            return ""
        matches.sort(key=lambda x: float(x.get("started_at") or 0.0), reverse=True)
        return str(matches[0].get("run_id") or "")


def stop_delegated_automation(run_id: str = "", *, quiet: bool = False) -> dict[str, Any]:
    """Stop an actively running delegated Automation AI Worker process cleanly."""
    with _JOBS_LOCK:
        target_id = str(run_id or "").strip()
        if not target_id:
            running = [j for j in _JOBS.values() if j.get("status") == "running"]
            running.sort(key=lambda x: x.get("started_at", 0.0), reverse=True)
            if not running:
                return {"status": "idle", "stopped": False, "message": "Tidak ada AI Worker Automation yang sedang berjalan."}
            target_id = str(running[0]["run_id"])
        job = _JOBS.get(target_id)
        ev = _CANCEL_EVENTS.get(target_id)
        proc = _ACTIVE_PROCS.get(target_id)

    if not job:
        return {"status": "not_found", "stopped": False, "message": f"Tugas AI Worker '{target_id}' tidak ditemukan."}

    if ev:
        ev.set()
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass

    with _JOBS_LOCK:
        if target_id in _JOBS and _JOBS[target_id].get("status") == "running":
            _JOBS[target_id]["status"] = "stopped"
            _JOBS[target_id]["finished_at"] = time.time()
            _JOBS[target_id]["error"] = "Dihentikan atas permintaan pengguna."

    if quiet:
        return {"status": "stopped", "stopped": True, "run_id": target_id}
    return {
        "status": "stopped",
        "stopped": True,
        "run_id": target_id,
        "workflow_name": job.get("workflow_name", ""),
        "executor": job.get("executor", ""),
        "message": (
            f"AI Worker untuk '{job.get('workflow_name', target_id)}' (run_id={target_id}) sudah dihentikan. "
            "Pengguna bisa melanjutkan/merevisi pada run_id yang sama (mode='resume') atau memulai baru dari awal (mode='new')."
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
                "STOP POLLING SEKARANG! AI Worker masih bekerja di latar belakang. "
                f"Sudah berjalan {elapsed} detik. Beri tahu pengguna progresnya dan tunggu perintah lanjutan (cek lagi / hentikan)."
                if stop
                else f"AI Worker masih bekerja ({elapsed} detik). Sampaikan singkat ke pengguna."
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
