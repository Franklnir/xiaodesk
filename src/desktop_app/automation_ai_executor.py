"""Dedicated Async Multi-CLI AI Worker for XiaoDesk Automation (and explicit user-requested delegation).

Lets Xiaozhi act like a human sending a voice prompt: when Xiaozhi triggers an Automation
(or when the user EXPLICITLY asks to delegate a task outside Automation), this executor runs
multi-step work asynchronously in the background via any detected AI CLI or OpenAI-compatible API:
  1) Antigravity CLI (`agy -p`)
  2) Hermes Agent (`hermes chat -Q -q`)
  3) OpenCode CLI (`opencode run`)
  4) Codex CLI (`codex exec`)
  5) Claude Code CLI (`claude -p`)
  6) Gemini CLI (`gemini -p`)
  7) Custom CLI (`automation_custom_cli`, e.g. `my-agent -p {prompt}`)
  8) User-configured OpenAI-compatible API (BYOK)

Features:
- Zero-setup CLI bridge embedded in prompts (`python main.py tool ...`) so ANY AI CLI can control
  Ego Lite, turn nodes green in XiaoDesk UI, and send WhatsApp without manual MCP JSON setup
- Concurrent multi-automation execution (multiple `run_id` threads & tracked `Popen` processes)
- Live subprocess tracking so `stop_delegated_automation()` genuinely kills active jobs
- Durable `run_id`: `mode="resume"` continues/revises the SAME `run_id` (optionally switching
  executor AFTER user confirmation); `mode="new"` starts fresh from Node 1
- Strict confirmation-before-fallback: never switches executor silently on failure; reports the
  error honestly + lists ready alternatives so Xiaozhi asks the user first
- Anti-loop polling guard (`MAX_CONSECUTIVE_POLLS = 3`) preventing >11 consecutive tool calls
"""

from __future__ import annotations

import json
import os
import shlex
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

VALID_EXECUTOR_MODES = (
    "auto",
    "antigravity_cli",
    "hermes_cli",
    "opencode_cli",
    "codex_cli",
    "claude_cli",
    "gemini_cli",
    "custom_cli",
    "openai_api",
    "off",
)

EXECUTOR_LABELS: dict[str, str] = {
    "antigravity_cli": "Antigravity CLI",
    "hermes_cli": "Hermes Agent",
    "opencode_cli": "OpenCode CLI",
    "codex_cli": "Codex CLI",
    "claude_cli": "Claude Code CLI",
    "gemini_cli": "Gemini CLI",
    "custom_cli": "Custom CLI",
    "openai_api": "OpenAI-Compatible API",
}


def _find_binary(name: str, extra_candidates: list[Path]) -> dict[str, Any]:
    found = shutil.which(name)
    if not found:
        for c in extra_candidates:
            if c.is_file():
                found = str(c)
                break
    return {"installed": bool(found), "path": found or ""}


def detect_antigravity_cli() -> dict[str, Any]:
    """Detect official Antigravity CLI (`agy` / `agy.exe`) on the machine."""
    return _find_binary(
        "agy",
        [
            Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "antigravity" / "bin" / "agy.exe",
            Path(os.environ.get("USERPROFILE", "")) / ".local" / "bin" / "agy.exe",
        ],
    )


def detect_hermes_cli() -> dict[str, Any]:
    """Detect Hermes Agent CLI (`hermes` / `hermes.exe`) on the machine."""
    return _find_binary(
        "hermes",
        [
            Path(os.environ.get("LOCALAPPDATA", "")) / "hermes" / "hermes-agent" / "venv" / "Scripts" / "hermes.exe",
            Path(os.environ.get("USERPROFILE", "")) / ".local" / "bin" / "hermes.exe",
            Path(os.environ.get("USERPROFILE", "")) / ".hermes" / "bin" / "hermes.exe",
        ],
    )


def detect_opencode_cli() -> dict[str, Any]:
    """Detect OpenCode CLI (`opencode` / `opencode.exe` / `opencode.cmd`) on the machine."""
    return _find_binary(
        "opencode",
        [
            Path(os.environ.get("APPDATA", "")) / "npm" / "opencode.cmd",
            Path(os.environ.get("LOCALAPPDATA", "")) / "opencode" / "bin" / "opencode.exe",
            Path(os.environ.get("USERPROFILE", "")) / ".opencode" / "bin" / "opencode.exe",
            Path(os.environ.get("USERPROFILE", "")) / "scoop" / "shims" / "opencode.exe",
        ],
    )


def detect_codex_cli() -> dict[str, Any]:
    """Detect OpenAI Codex CLI (`codex` / `codex.cmd`) on the machine."""
    return _find_binary(
        "codex",
        [
            Path(os.environ.get("APPDATA", "")) / "npm" / "codex.cmd",
            Path(os.environ.get("USERPROFILE", "")) / ".local" / "bin" / "codex.exe",
        ],
    )


def detect_claude_cli() -> dict[str, Any]:
    """Detect Claude Code CLI (`claude` / `claude.cmd`) on the machine."""
    return _find_binary(
        "claude",
        [
            Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd",
            Path(os.environ.get("USERPROFILE", "")) / ".local" / "bin" / "claude.exe",
        ],
    )


def detect_gemini_cli() -> dict[str, Any]:
    """Detect Gemini CLI (`gemini` / `gemini.cmd`) on the machine."""
    return _find_binary(
        "gemini",
        [
            Path(os.environ.get("APPDATA", "")) / "npm" / "gemini.cmd",
            Path(os.environ.get("USERPROFILE", "")) / ".local" / "bin" / "gemini.exe",
        ],
    )


def _detect_all_clis() -> dict[str, dict[str, Any]]:
    return {
        "antigravity_cli": detect_antigravity_cli(),
        "hermes_cli": detect_hermes_cli(),
        "opencode_cli": detect_opencode_cli(),
        "codex_cli": detect_codex_cli(),
        "claude_cli": detect_claude_cli(),
        "gemini_cli": detect_gemini_cli(),
    }


def _normalize_executor_alias(name: str) -> str:
    raw = str(name or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "agy": "antigravity_cli",
        "antigravity": "antigravity_cli",
        "antigravity_cli": "antigravity_cli",
        "hermes": "hermes_cli",
        "hermes_agent": "hermes_cli",
        "hermes_cli": "hermes_cli",
        "opencode": "opencode_cli",
        "opencode_cli": "opencode_cli",
        "codex": "codex_cli",
        "codex_cli": "codex_cli",
        "claude": "claude_cli",
        "claude_code": "claude_cli",
        "claude_cli": "claude_cli",
        "gemini": "gemini_cli",
        "gemini_cli": "gemini_cli",
        "custom": "custom_cli",
        "custom_cli": "custom_cli",
        "openai": "openai_api",
        "openai_api": "openai_api",
        "api": "openai_api",
        "auto": "auto",
        "off": "off",
    }
    return aliases.get(raw, raw)


def resolve_automation_executor(db: Any, *, preferred_executor: str = "") -> dict[str, Any]:
    """Determine which AI Worker executor is active & list all ready executors on this PC."""
    mode = str(db.get_setting("automation_ai_mode", "auto") or "auto").strip().lower()
    if mode not in VALID_EXECUTOR_MODES:
        mode = "auto"

    clis = _detect_all_clis()
    custom_cli = str(db.get_setting("automation_custom_cli", "") or "").strip()
    llm_url = str(db.get_setting("llm_base_url", "") or "").strip()
    llm_model = str(db.get_setting("llm_model", "") or "").strip()
    llm_key = str(db.get_setting("llm_api_key", "") or "").strip()
    has_openai = bool(llm_url and llm_model and (llm_key or "localhost" in llm_url or "127.0.0.1" in llm_url))

    # Build ordered list of ALL ready executors on this PC
    ready_order = [
        "antigravity_cli",
        "hermes_cli",
        "opencode_cli",
        "codex_cli",
        "claude_cli",
        "gemini_cli",
    ]
    available: list[dict[str, str]] = []
    for key in ready_order:
        if clis[key]["installed"]:
            available.append({"key": key, "label": EXECUTOR_LABELS[key], "path": clis[key]["path"]})
    if custom_cli:
        available.append({"key": "custom_cli", "label": EXECUTOR_LABELS["custom_cli"], "path": custom_cli})
    if has_openai:
        available.append({"key": "openai_api", "label": EXECUTOR_LABELS["openai_api"], "path": f"{llm_model} @ {llm_url}"})

    ready_keys = {a["key"] for a in available}

    pref = _normalize_executor_alias(preferred_executor)
    if pref and pref not in ("auto", "off"):
        active = pref if pref in ready_keys else "unavailable"
    elif mode == "off":
        active = "off"
    elif mode == "auto":
        active = available[0]["key"] if available else "off"
    else:
        active = mode if mode in ready_keys else "off"

    return {
        "mode": mode,
        "requested_executor": pref,
        "active": active,
        "available_executors": available,
        "agy_installed": clis["antigravity_cli"]["installed"],
        "agy_path": clis["antigravity_cli"]["path"],
        "hermes_installed": clis["hermes_cli"]["installed"],
        "hermes_path": clis["hermes_cli"]["path"],
        "opencode_installed": clis["opencode_cli"]["installed"],
        "opencode_path": clis["opencode_cli"]["path"],
        "codex_installed": clis["codex_cli"]["installed"],
        "codex_path": clis["codex_cli"]["path"],
        "claude_installed": clis["claude_cli"]["installed"],
        "claude_path": clis["claude_cli"]["path"],
        "gemini_installed": clis["gemini_cli"]["installed"],
        "gemini_path": clis["gemini_cli"]["path"],
        "custom_cli": custom_cli,
        "openai_ready": has_openai,
        "llm_base_url": llm_url,
        "llm_model": llm_model,
        "clis": clis,
    }


def _cli_bridge_instructions() -> str:
    main_py = Path(__file__).resolve().parents[2] / "main.py"
    return (
        "\nJembatan CLI Bawaan XiaoDesk (NOL SETUP — langsung bisa dipakai dari terminal tanpa setup MCP):\n"
        f'  python "{main_py}" tool <nama_tool> --json \'<json_args>\'\n'
        "Contoh tool penting:\n"
        "  - list                     : lihat semua tool XiaoDesk yang tersedia\n"
        "  - automation.status        : cek posisi & status node terbaru\n"
        "  - automation.plan_node     : kirim rencana pemahaman node (run_id, nd_id, goal, checklist, done_when)\n"
        "  - ego.open / ego.snapshot / ego.act / ego.batch : kendalikan browser Ego Lite (sudah login akun user)\n"
        "  - automation.confirm_node  : hijaukan node di UI XiaoDesk setelah selesai (run_id, nd_id, verified=true, extracted_data)\n"
        "  - automation.send_wa       : kirim laporan akhir ke WhatsApp user bila diminta node\n"
    )


def build_automation_context_prompt(
    wf: dict[str, Any],
    run: dict[str, Any] | None,
    *,
    mode: str,
    user_note: str = "",
) -> str:
    """Build a structured context packet so ANY AI CLI/API understands every node & state."""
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
        _cli_bridge_instructions()
        + "\nAturan Eksekusi:\n"
        "- Pahami setiap node beserta pengaturan & aturannya secara menyeluruh.\n"
        "- Jika mode='resume', lewati node yang sudah COMPLETED dan langsung selesaikan/revisi mulai dari node yang belum selesai atau error.\n"
        "- Jika mode='new', kerjakan berurutan dari Node 1 sampai node terakhir.\n"
        "- Gunakan Jembatan CLI di atas (atau MCP XiaoDesk jika aktif) untuk menggerakkan Ego Lite, menghijaukan node, dan mengirim WhatsApp.\n"
        "- Kembalikan ringkasan hasil akhir yang jelas, ringkas, dan terverifikasi dalam Bahasa Indonesia."
    )
    return "\n".join(lines)


def _build_cli_command(active: str, cfg: dict[str, Any], prompt: str) -> tuple[list[str], str]:
    """Build subprocess argv + display label for the selected CLI executor."""
    if active == "antigravity_cli":
        return [cfg["agy_path"], "-p", prompt], "Antigravity CLI"
    if active == "hermes_cli":
        return [cfg["hermes_path"], "chat", "-Q", "-q", prompt], "Hermes Agent"
    if active == "opencode_cli":
        return [cfg["opencode_path"], "run", prompt], "OpenCode CLI"
    if active == "codex_cli":
        return [cfg["codex_path"], "exec", prompt], "Codex CLI"
    if active == "claude_cli":
        return [cfg["claude_path"], "-p", prompt], "Claude Code CLI"
    if active == "gemini_cli":
        return [cfg["gemini_path"], "-p", prompt], "Gemini CLI"
    if active == "custom_cli":
        tpl = str(cfg.get("custom_cli") or "").strip()
        raw_parts = shlex.split(tpl, posix=(os.name != "nt"))
        parts = [
            p[1:-1] if len(p) >= 2 and ((p[0] == '"' and p[-1] == '"') or (p[0] == "'" and p[-1] == "'")) else p
            for p in raw_parts
        ]
        if any("{prompt}" in p for p in parts):
            argv = [p.replace("{prompt}", prompt) for p in parts]
        else:
            argv = parts + [prompt]
        return argv, "Custom CLI"
    raise ValueError(f"Eksekutor CLI tidak dikenal: {active}")


def _run_cli_process(
    run_id: str,
    cmd: list[str],
    cancel_ev: threading.Event,
    *,
    label: str,
    timeout_s: int = 240,
) -> tuple[str, str]:
    """Run an external AI CLI via Popen with real stop/cancel support."""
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
    """Execute reasoning via user-configured OpenAI-compatible API."""
    if cancel_ev.is_set():
        return "stopped", "Eksekusi dibatalkan sebelum dimulai."
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Anda adalah AI Worker Eksekutor XiaoDesk. Jawab ringkas, akurat, dan terstruktur dalam Bahasa Indonesia."},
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


def _launch_background_job(
    db: Any,
    *,
    run_id: str,
    wf_id: str,
    workflow_name: str,
    mode: str,
    user_note: str,
    prompt: str,
    kind: str = "automation",
    preferred_executor: str = "",
) -> dict[str, Any]:
    """Shared async worker launcher for Automation and explicit user-requested delegation."""
    cfg = resolve_automation_executor(db, preferred_executor=preferred_executor)
    active = cfg["active"]
    avail = cfg["available_executors"]

    if active == "unavailable":
        avail_names = ", ".join(f"{a['label']} ({a['key']})" for a in avail) or "tidak ada"
        return {
            "delegated": False,
            "status": "executor_unavailable",
            "requested_executor": cfg["requested_executor"],
            "available_executors": avail,
            "message": (
                f"Eksekutor '{preferred_executor}' tidak terpasang atau belum siap di PC ini. "
                f"Eksekutor yang tersedia saat ini: {avail_names}. "
                "Tanyakan konfirmasi pengguna terlebih dahulu sebelum beralih ke eksekutor lain."
            ),
        }
    if active == "off":
        return {
            "delegated": False,
            "status": "no_executor",
            "available_executors": avail,
            "reason": "Tidak ada AI Worker eksekutor yang aktif atau terdeteksi di PC ini.",
        }

    # If the same run_id already has a live process, stop it cleanly before resuming/revising
    stop_delegated_automation(run_id, quiet=True)
    llm_key = str(db.get_setting("llm_api_key", "") or "").strip() if active == "openai_api" else ""
    cancel_ev = threading.Event()
    now = time.time()
    job = {
        "run_id": run_id,
        "kind": kind,
        "wf_id": wf_id,
        "workflow_name": workflow_name,
        "mode": mode,
        "user_note": user_note,
        "executor": active,
        "executor_label": EXECUTOR_LABELS.get(active, active),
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
        if active == "openai_api":
            status, out = _run_openai_compatible(cfg["llm_base_url"], cfg["llm_model"], llm_key, prompt, cancel_ev)
        else:
            try:
                argv, label = _build_cli_command(active, cfg, prompt)
                status, out = _run_cli_process(run_id, argv, cancel_ev, label=label)
            except Exception as exc:
                status, out = "error", f"Gagal menyiapkan perintah {active}: {exc}"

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
                category="automation_ai" if kind == "automation" else "ai_worker",
                action=f"{active}:{mode}",
                status="success" if status == "completed" else status,
                summary=f"[{workflow_name}] {(out or '')[:220]}",
                details={"run_id": run_id, "kind": kind, "executor": active, "mode": mode, "user_note": user_note, "output": out[:2000]},
            )
        except Exception:
            pass

    threading.Thread(target=_worker, name=f"aiw-{run_id[:10]}", daemon=True).start()
    exec_label = EXECUTOR_LABELS.get(active, active)
    return {
        "delegated": True,
        "status": "delegated_running",
        "kind": kind,
        "run_id": run_id,
        "mode": mode,
        "executor": active,
        "executor_label": exec_label,
        "workflow_name": workflow_name,
        "stop_polling": True,
        "ai_instruction": (
            f"Tugas '{workflow_name}' (run_id={run_id}) telah diserahkan ke {exec_label} di latar belakang. "
            f"Sampaikan langsung ke pengguna bahwa tugas sedang dikerjakan oleh {exec_label}; pengguna bisa menanyakan "
            "'cek status', meminta 'hentikan' (automation.stop), atau meminta 'revisi/lanjutkan' nanti. JANGAN polling terus-menerus."
        ),
    }


def start_delegated_automation(
    db: Any,
    wf: dict[str, Any],
    run_id: str,
    *,
    mode: str = "new",
    user_note: str = "",
    preferred_executor: str = "",
) -> dict[str, Any]:
    """Launch Automation AI Worker asynchronously in background thread & return immediately."""
    run = db.get_run(run_id) if run_id else None
    prompt = build_automation_context_prompt(wf, run, mode=mode, user_note=user_note)
    return _launch_background_job(
        db,
        run_id=run_id,
        wf_id=str(wf.get("wf_id") or ""),
        workflow_name=str(wf.get("name") or ""),
        mode=mode,
        user_note=user_note,
        prompt=prompt,
        kind="automation",
        preferred_executor=preferred_executor,
    )


def start_delegated_custom_task(
    db: Any,
    run_id: str,
    task: str,
    *,
    preferred_executor: str = "",
) -> dict[str, Any]:
    """Launch an explicit user-requested AI Worker task OUTSIDE Automation."""
    prompt = (
        "Anda adalah AI Worker XiaoDesk yang diminta secara eksplisit oleh pengguna melalui asisten suara Xiaozhi.\n"
        f"Run ID: {run_id}\n"
        f"Tugas dari pengguna:\n{task.strip()}\n"
        + _cli_bridge_instructions()
        + "\nKerjakan tugas dengan tuntas, akurat, dan kembalikan ringkasan hasil yang jelas dalam Bahasa Indonesia."
    )
    return _launch_background_job(
        db,
        run_id=run_id,
        wf_id="",
        workflow_name=f"Tugas AI: {task.strip()[:48]}",
        mode="new",
        user_note=task.strip()[:200],
        prompt=prompt,
        kind="custom_task",
        preferred_executor=preferred_executor,
    )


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


def list_delegated_jobs(limit: int = 12) -> list[dict[str, Any]]:
    """List currently running and recent parallel AI Worker jobs."""
    now = time.time()
    with _JOBS_LOCK:
        items = list(_JOBS.values())
    items.sort(key=lambda x: float(x.get("started_at") or 0.0), reverse=True)
    out: list[dict[str, Any]] = []
    for j in items[: max(1, limit)]:
        elapsed = round((j["finished_at"] or now) - j["started_at"], 1)
        out.append({
            "run_id": j["run_id"],
            "kind": j.get("kind", "automation"),
            "workflow_name": j.get("workflow_name", ""),
            "executor": j.get("executor", ""),
            "executor_label": j.get("executor_label", j.get("executor", "")),
            "mode": j.get("mode", "new"),
            "status": j.get("status", ""),
            "elapsed_seconds": elapsed,
        })
    return out


def stop_delegated_automation(run_id: str = "", *, quiet: bool = False) -> dict[str, Any]:
    """Stop an actively running delegated AI Worker process cleanly."""
    with _JOBS_LOCK:
        target_id = str(run_id or "").strip()
        if not target_id:
            running = [j for j in _JOBS.values() if j.get("status") == "running"]
            running.sort(key=lambda x: x.get("started_at", 0.0), reverse=True)
            if not running:
                return {"status": "idle", "stopped": False, "message": "Tidak ada AI Worker yang sedang berjalan."}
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
        "executor_label": job.get("executor_label", job.get("executor", "")),
        "message": (
            f"AI Worker untuk '{job.get('workflow_name', target_id)}' (run_id={target_id}) sudah dihentikan. "
            "Pengguna bisa melanjutkan/merevisi pada run_id yang sama (mode='resume') atau memulai baru dari awal (mode='new')."
        ),
    }


def get_delegated_status(run_id: str, db: Any = None) -> dict[str, Any] | None:
    """Return status of a delegated AI job with anti-loop guard & confirmation-gated fallback info."""
    with _JOBS_LOCK:
        job = dict(_JOBS.get(run_id) or {})
    if not job:
        return None

    now = time.time()
    elapsed = round((job["finished_at"] or now) - job["started_at"], 1)
    exec_label = job.get("executor_label") or EXECUTOR_LABELS.get(job["executor"], job["executor"])

    if job["status"] == "running":
        with _JOBS_LOCK:
            hist = [t for t in _POLL_TRACKER.get(run_id, []) if now - t <= POLL_WINDOW_SECONDS]
            hist.append(now)
            _POLL_TRACKER[run_id] = hist
            poll_count = len(hist)
        stop = poll_count >= MAX_CONSECUTIVE_POLLS
        return {
            "run_id": run_id,
            "kind": job.get("kind", "automation"),
            "workflow_name": job.get("workflow_name", ""),
            "executor": job["executor"],
            "executor_label": exec_label,
            "mode": job["mode"],
            "status": "running",
            "elapsed_seconds": elapsed,
            "poll_count": poll_count,
            "stop_polling": stop,
            "ai_instruction": (
                f"STOP POLLING SEKARANG! {exec_label} masih bekerja di latar belakang "
                f"({elapsed} detik). Beri tahu pengguna progresnya dan tunggu perintah lanjutan (cek lagi / hentikan)."
                if stop
                else f"{exec_label} masih bekerja ({elapsed} detik). Sampaikan singkat ke pengguna."
            ),
        }

    resp: dict[str, Any] = {
        "run_id": run_id,
        "kind": job.get("kind", "automation"),
        "workflow_name": job.get("workflow_name", ""),
        "executor": job["executor"],
        "executor_label": exec_label,
        "mode": job["mode"],
        "status": job["status"],
        "elapsed_seconds": elapsed,
        "stop_polling": True,
        "result_text": job.get("result_text", ""),
        "error": job.get("error", ""),
    }

    if job["status"] == "error":
        fallback_candidates: list[dict[str, str]] = []
        if db is not None:
            try:
                cfg = resolve_automation_executor(db)
                fallback_candidates = [
                    {"key": a["key"], "label": a["label"]}
                    for a in (cfg.get("available_executors") or [])
                    if a["key"] != job["executor"]
                ]
            except Exception:
                fallback_candidates = []
        resp["needs_user_confirmation_for_fallback"] = bool(fallback_candidates)
        resp["fallback_candidates"] = fallback_candidates
        if fallback_candidates:
            cand_txt = ", ".join(f"{c['label']} ({c['key']})" for c in fallback_candidates)
            resp["ai_instruction"] = (
                f"{exec_label} gagal menyelesaikan tugas ({job.get('error', '')[:160]}). "
                "JANGAN langsung pindah ke eksekutor lain diam-diam! "
                f"Laporkan error ini secara jujur ke pengguna, sebutkan eksekutor lain yang siap di PC ini ({cand_txt}), "
                "lalu TANYAKAN KONFIRMASI pengguna apakah ingin melanjutkan pada run_id yang sama (mode='resume') memakai salah satu eksekutor tersebut."
            )
        else:
            resp["ai_instruction"] = (
                f"{exec_label} gagal menyelesaikan tugas ({job.get('error', '')[:160]}) dan tidak ada eksekutor AI lain yang siap di PC ini. "
                "Laporkan secara jujur ke pengguna."
            )
    elif job["status"] == "completed":
        resp["ai_instruction"] = f"Tugas selesai dikerjakan oleh {exec_label}. Sampaikan ringkasan hasilnya ke pengguna."
    else:
        resp["ai_instruction"] = f"Tugas berstatus '{job['status']}'. Sampaikan singkat ke pengguna."

    return resp
