"""Safe MCP tools letting Xiaozhi list, run, inspect, and retry XiaoDesk Automations.

Deliberately NO create/edit/delete workflow or node tools: only the user builds
workflows inside XiaoDesk Desktop Studio to prevent broken or conflicting graphs.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.mcp.tooling import McpTool, Property, PropertyList, PropertyType
from src.utils.user_hub import ensure_user_hub


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _format_run_summary(run: dict[str, Any] | None) -> dict[str, Any]:
    if not run:
        return {}
    steps = []
    for s in run.get("steps") or []:
        steps.append(
            {
                "order": s.get("step_order") or 0,
                "nd_id": s.get("nd_id", ""),
                "label": s.get("label", ""),
                "node_type": s.get("node_type", ""),
                "status": s.get("status", ""),
                "attempt_count": s.get("attempt_count", 1),
                "duration_ms": s.get("duration_ms", 0),
                "output_preview": str(s.get("output_text") or "")[:300],
                "output_file_id": s.get("output_file_id", ""),
                "output_file_path": s.get("output_file_path", ""),
                "proof": s.get("proof") or {},
                "error": s.get("error", ""),
                "fix_hint": s.get("fix_hint", ""),
            }
        )
    done = int(run.get("completed_nodes") or 0)
    total = int(run.get("total_nodes") or len(steps))
    return {
        "run_id": run.get("run_id", ""),
        "wf_id": run.get("wf_id", ""),
        "workflow_name": run.get("workflow_name", ""),
        "req_id": run.get("req_id", ""),
        "status": run.get("status", ""),
        "phase": run.get("phase", ""),
        "attempt_count": int(run.get("attempt_count") or 1),
        "progress": f"{done}/{total} node selesai",
        "current_node": run.get("current_node_label", ""),
        "resumed_from_nd_id": run.get("resumed_from_nd_id", ""),
        "error": run.get("error", ""),
        "fix_hint": run.get("fix_hint", ""),
        "duration_ms": int(run.get("duration_ms") or 0),
        "started_at": run.get("started_at", ""),
        "updated_at": run.get("updated_at", ""),
        "steps": steps,
    }


def _open_runtime(config: dict[str, Any]):
    """Open shared SQLite DB + orchestrator backed by Documents/XiaoDesk/Data/xiaodesk.db."""
    from src.desktop_app.database import XiaoDeskDatabase
    from src.desktop_app.wa_client import WaBridgeClient
    from src.desktop_app.workflow_engine import WorkflowRunner
    from src.mcp.tools.ego.service import EgoBrowserService

    hub = ensure_user_hub(config)
    data_dir = Path(hub["home"]) / "Data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db = XiaoDeskDatabase(data_dir / "xiaodesk.db")
    ego = EgoBrowserService(output_dir=hub["output"])
    wa = WaBridgeClient(auth_dir=data_dir / "wa_auth", db=db)
    runner = WorkflowRunner(db=db, output_dir=hub["output"], ego_service=ego, wa_client=wa)
    return db, runner, wa


def register_automation_tools(
    add_tool: Callable[[McpTool], None],
    *,
    config: dict[str, Any],
    runtime_provider: Callable[[], tuple[Any, Any, Any]] | None = None,
) -> None:
    """Register 8 safe automation.* tools (list, run, status, retry, confirm_node, plan_node, resume, send_wa). NO create/delete tools."""

    def _acquire():
        if runtime_provider is not None:
            db, runner, wa = runtime_provider()
            return db, runner, wa, False
        db, runner, wa = _open_runtime(config)
        return db, runner, wa, True

    async def _list(_args: dict[str, Any]) -> str:
        db, _runner, _wa, owns = _acquire()
        try:
            items = []
            for w in db.list_workflows():
                full = db.get_workflow(w["wf_id"]) or {}
                nodes = [
                    {
                        "order": i,
                        "nd_id": n["nd_id"],
                        "label": n["label"],
                        "node_type": n["node_type"],
                        "skill": n.get("skill") or "",
                        "prompt": str(n.get("prompt") or "").strip(),
                        "config": {
                            k: v for k, v in (n.get("config") or {}).items()
                            if k not in ("api_key", "token", "password", "secret")
                        },
                    }
                    for i, n in enumerate(full.get("nodes") or [], start=1)
                ]
                items.append(
                    {
                        "index": w["index"],
                        "voice_trigger": w["voice_trigger"],
                        "wf_id": w["wf_id"],
                        "name": w["name"],
                        "node_count": w["node_count"],
                        "nodes": nodes,
                        "last_run": w.get("last_run"),
                    }
                )
            return _dump(
                {
                    "status": "success",
                    "count": len(items),
                    "automations": items,
                    "policy": "AI hanya boleh menjalankan, mengecek status, dan mengulang node. Pembuatan/pengubahan node dilakukan pengguna di XiaoDesk Desktop.",
                }
            )
        finally:
            if owns:
                db.close()

    async def _run(args: dict[str, Any]) -> str:
        import asyncio
        from src.desktop_app.automation_ai_executor import (
            get_latest_delegated_run_id,
            resolve_automation_executor,
            start_delegated_automation,
        )
        from src.desktop_app.security import new_id

        target = str(args.get("target") or "").strip()
        mode = str(args.get("mode") or "auto").strip().lower()
        user_note = str(args.get("user_note") or "").strip()
        preferred_executor = str(args.get("executor") or "").strip()
        max_steps = int(args.get("max_steps") or 0)
        defer_wa = bool(args.get("defer_wa") or False)
        if not target:
            return _dump({"status": "error", "message": "Sebutkan nama atau nomor automation (mis. 'automation 1')."})
        db, runner, _wa, owns = _acquire()
        try:
            wf, idx = db.resolve_workflow_target(target)
            if not wf:
                avail = [f"#{w['index']} {w['name']}" for w in db.list_workflows()]
                return _dump(
                    {
                        "status": "error",
                        "message": f"Automation '{target}' tidak ditemukan.",
                        "available": avail,
                    }
                )
            full_wf = db.get_workflow(wf["wf_id"]) or wf
            recent_runs = db.list_runs(wf_id=wf["wf_id"], limit=5)
            unfinished = next((r for r in recent_runs if r.get("status") in ("paused", "error", "cancelled", "running", "stopped")), None)
            latest_deleg_id = get_latest_delegated_run_id(wf["wf_id"])

            # Bedakan tegas 'resume' (pakai run_id terakhir tanpa buat riwayat baru) vs 'new' (buat run_id baru)
            if mode == "resume":
                eff_mode = "resume"
            elif mode == "new":
                eff_mode = "new"
            else:
                eff_mode = "new"

            # Jika Eksekutor AI khusus Automation aktif (Antigravity CLI, OpenCode CLI, atau OpenAI-compatible API),
            # serahkan tugas secara async agar Xiaozhi cukup berperan seperti pengirim prompt & tidak timeout.
            exec_cfg = resolve_automation_executor(db, preferred_executor=preferred_executor)
            if exec_cfg["active"] != "off":
                reused_id = ""
                if eff_mode == "resume":
                    if unfinished:
                        reused_id = str(unfinished["run_id"])
                    elif latest_deleg_id:
                        reused_id = latest_deleg_id
                    elif recent_runs:
                        reused_id = str(recent_runs[0]["run_id"])
                use_run_id = reused_id or new_id("run")
                delegated = start_delegated_automation(
                    db,
                    full_wf,
                    use_run_id,
                    mode=eff_mode,
                    user_note=user_note,
                    preferred_executor=preferred_executor,
                )
                delegated["automation_index"] = idx
                delegated["reused_existing_run"] = bool(reused_id)
                return _dump(delegated)

            req_id = new_id("req")
            if eff_mode == "resume" and unfinished:
                res = await asyncio.to_thread(
                    runner.retry_run_sync,
                    unfinished["run_id"],
                    req_id=req_id,
                    max_steps=max_steps,
                )
            else:
                res = await asyncio.to_thread(
                    runner.run_workflow_sync,
                    wf["wf_id"],
                    req_id=req_id,
                    max_steps=max_steps,
                    defer_wa=defer_wa,
                )
            return _dump(
                {
                    "status": res.get("status", "error"),
                    "goal_status": res.get("goal_status", ""),
                    "phase": res.get("phase", ""),
                    "run_id": res.get("run_id", ""),
                    "automation_index": idx,
                    "automation_name": wf["name"],
                    "preflight": res.get("preflight"),
                    "node_directives": res.get("node_directives") or [],
                    "pending_nd_id": res.get("pending_nd_id", ""),
                    "pending_node_directive": res.get("pending_node_directive"),
                    "attempts_summary": res.get("attempts_summary") or [],
                    "prompt_compliance": res.get("prompt_compliance") or [],
                    "next_actions_for_ai": res.get("next_actions_for_ai") or [],
                    "ai_instruction": res.get("ai_instruction", ""),
                    "needs_ai_wa_handoff": bool(res.get("needs_ai_wa_handoff")),
                    "pending_wa_nd_id": res.get("pending_wa_nd_id", ""),
                    "next_node_label": res.get("next_node_label", ""),
                    "ask_user": res.get("ask_user", ""),
                    "run": _format_run_summary(res.get("run")),
                    "error": res.get("error", ""),
                    "fix_hint": res.get("fix_hint", ""),
                }
            )
        finally:
            if owns:
                db.close()

    async def _status(args: dict[str, Any]) -> str:
        from src.desktop_app.automation_ai_executor import get_delegated_status

        run_id = str(args.get("run_id") or "").strip()
        target = str(args.get("target") or "").strip()
        db, _runner, _wa, owns = _acquire()
        try:
            if run_id:
                deleg = get_delegated_status(run_id, db=db)
                run = db.get_run(run_id)
                if not run and not deleg:
                    return _dump({"status": "error", "message": f"Riwayat run '{run_id}' tidak ditemukan."})
                return _dump({"status": "success", "run": _format_run_summary(run) if run else None, "delegated_ai": deleg})
            if target:
                wf, idx = db.resolve_workflow_target(target)
                if not wf:
                    return _dump({"status": "error", "message": f"Automation '{target}' tidak ditemukan."})
                runs = db.list_runs(wf_id=wf["wf_id"], limit=1)
                if not runs:
                    return _dump({"status": "success", "automation_index": idx, "automation_name": wf["name"], "run": None, "message": "Belum pernah dijalankan."})
                deleg = get_delegated_status(str(runs[0].get("run_id") or ""), db=db)
                return _dump({"status": "success", "automation_index": idx, "automation_name": wf["name"], "run": _format_run_summary(runs[0]), "delegated_ai": deleg})
            runs = db.list_runs(limit=1)
            if not runs:
                return _dump({"status": "success", "run": None, "message": "Belum ada riwayat eksekusi automation."})
            deleg = get_delegated_status(str(runs[0].get("run_id") or ""), db=db)
            return _dump({"status": "success", "run": _format_run_summary(runs[0]), "delegated_ai": deleg})
        finally:
            if owns:
                db.close()

    async def _retry(args: dict[str, Any]) -> str:
        import asyncio
        from src.desktop_app.security import new_id

        run_id = str(args.get("run_id") or "").strip()
        from_node = str(args.get("from_node") or "").strip()
        skip_node = str(args.get("skip_node") or "").strip()
        max_steps = int(args.get("max_steps") or 0)
        db, runner, _wa, owns = _acquire()
        try:
            if not run_id:
                runs = db.list_runs(limit=10)
                failed = next((r for r in runs if r["status"] in ("paused", "error", "cancelled")), None)
                if not failed:
                    return _dump({"status": "error", "message": "Tidak ada riwayat run tertunda/gagal. Sebutkan run_id jika ingin mengulang run tertentu."})
                run_id = failed["run_id"]
            req_id = new_id("req")
            res = await asyncio.to_thread(
                runner.retry_run_sync,
                run_id,
                from_node=from_node,
                req_id=req_id,
                max_steps=max_steps,
                skip_node=skip_node,
            )
            if res.get("message") and not res.get("run"):
                return _dump(res)
            return _dump(
                {
                    "status": res.get("status", "error"),
                    "goal_status": res.get("goal_status", ""),
                    "phase": res.get("phase", ""),
                    "run_id": res.get("run_id", ""),
                    "upgraded_existing_run": True,
                    "node_directives": res.get("node_directives") or [],
                    "pending_nd_id": res.get("pending_nd_id", ""),
                    "pending_node_directive": res.get("pending_node_directive"),
                    "attempts_summary": res.get("attempts_summary") or [],
                    "prompt_compliance": res.get("prompt_compliance") or [],
                    "next_actions_for_ai": res.get("next_actions_for_ai") or [],
                    "ai_instruction": res.get("ai_instruction", ""),
                    "next_node_label": res.get("next_node_label", ""),
                    "ask_user": res.get("ask_user", ""),
                    "run": _format_run_summary(res.get("run")),
                    "error": res.get("error", ""),
                    "fix_hint": res.get("fix_hint", ""),
                }
            )
        finally:
            if owns:
                db.close()

    add_tool(
        McpTool(
            name="automation.list",
            description="Lihat daftar automation buatan pengguna beserta prompt & pengaturan lengkap tiap node (URL, profil Google, space, path, skill). WAJIB dibaca agar paham perintah user & pengaturan node sebelum menjalankan. Baca-saja; AI tidak boleh membuat/mengubah node.",
            properties=PropertyList([]),
            callback=_list,
        )
    )
    async def _send_wa(args: dict[str, Any]) -> str:
        import asyncio
        from src.desktop_app.security import new_id
        from src.desktop_app.workflow_engine import format_wa_report, validate_wa_readiness

        message = str(args.get("message") or "").strip()
        title = str(args.get("title") or "Laporan XiaoDesk").strip() or "Laporan XiaoDesk"
        file_id = str(args.get("file_id") or "").strip()
        run_id = str(args.get("run_id") or "").strip()
        if not message and not file_id:
            return _dump({"status": "error", "message": "Isi 'message' atau 'file_id' sebelum mengirim ke WhatsApp."})

        db, _runner, wa, owns = _acquire()
        try:
            file_path = ""
            file_name = ""
            if file_id:
                rec = db.get_file(file_id)
                if not rec:
                    return _dump({"status": "error", "message": f"File '{file_id}' tidak ditemukan di indeks Output XiaoDesk."})
                file_path = str(rec.get("full_path") or "")
                file_name = str(rec.get("name") or "")

            wf_name = ""
            source_url = ""
            wa_prompt = ""
            run_row = db.get_run(run_id) if run_id else None
            upstream_steps: list[dict[str, Any]] = []
            if run_row:
                wf_name = str(run_row.get("workflow_name") or "")
                upstream_steps = list(run_row.get("steps") or [])
                for s in upstream_steps:
                    pr = s.get("proof") or {}
                    if pr.get("url") and not source_url:
                        source_url = str(pr["url"])
                wa_step_meta = next((s for s in upstream_steps if s.get("node_type") == "wa"), None)
                if wa_step_meta:
                    wf_obj = db.get_workflow(run_row.get("wf_id") or "") or {}
                    wa_node = next(
                        (n for n in (wf_obj.get("nodes") or []) if n.get("nd_id") == wa_step_meta.get("nd_id")),
                        None,
                    )
                    wa_prompt = str((wa_node or {}).get("prompt") or "")

            # Strict readiness gate: cook & plate first before serving to WhatsApp!
            wa_ok, wa_reasons = validate_wa_readiness(
                message,
                file_path=file_path,
                upstream_steps=upstream_steps if run_row else None,
                node_prompt=wa_prompt,
            )
            if not wa_ok:
                reason_txt = "; ".join(wa_reasons)
                db.log_conversation(
                    category="wa",
                    actor="xiaodesk",
                    direction="internal",
                    title="WhatsApp ditahan (bahan belum siap / node belum terkonfirmasi)",
                    detail=reason_txt,
                    status="warn",
                    run_id=run_id,
                )
                return _dump({
                    "status": "blocked",
                    "missing": wa_reasons,
                    "message": f"WhatsApp ditahan agar laporan mentah/tidak lengkap tidak terkirim: {reason_txt}",
                })

            formatted = format_wa_report(
                message or "Lampiran hasil otomasi siap dibuka.",
                title=title,
                workflow_name=wf_name,
                source_url=source_url,
                file_name=file_name,
            )
            req_id = new_id("req")
            res = await asyncio.to_thread(
                wa.send_output,
                caption=formatted,
                file_path=file_path,
                file_id=file_id,
                req_id=req_id,
                run_id=run_id,
            )
            if res.get("status") != "success":
                return _dump({"status": "error", "wa_id": res.get("wa_id", ""), "message": res.get("message", "Gagal mengirim ke WhatsApp.")})

            # If this finishes a paused run waiting on a WA handoff step, mark that step & run complete!
            if run_row and run_row.get("status") == "paused":
                steps = run_row.get("steps") or []
                wa_step = next((s for s in steps if s.get("node_type") == "wa" and s.get("status") in ("pending", "running", "paused", "error")), None)
                if wa_step:
                    db.record_run_step(
                        run_id=run_id,
                        nd_id=wa_step["nd_id"],
                        node_type="wa",
                        label=wa_step["label"],
                        status="success",
                        step_order=int(wa_step.get("step_order") or len(steps)),
                        req_id=req_id,
                        output_text=formatted,
                        output_file_id=file_id,
                        output_file_path=file_path,
                        proof={
                            "kind": "whatsapp",
                            "wa_id": res.get("wa_id", ""),
                            "phone": res.get("phone", ""),
                            "file_id": file_id,
                            "composed_by": "mcp_ai",
                            "confirmed": True,
                            "confirmed_by": "mcp_ai",
                            "goal_status": "completed",
                            "phase": "verified",
                        },
                    )
                    done_count = sum(1 for s in (db.get_run(run_id) or {}).get("steps") or [] if s.get("status") in ("success", "skipped"))
                    total_count = int(run_row.get("total_nodes") or len(steps))
                    db.finish_run(
                        run_id,
                        status="success",
                        summary=f"Laporan rapi dikirim ke WA ({res.get('wa_id', '')})",
                        completed_nodes=done_count,
                        total_nodes=total_count,
                    )
                    db.set_run_phase(run_id, "")

            db.log_tool(
                "automation.send_wa",
                status="ok",
                summary=f"Terkirim ke WA ({res.get('wa_id', '')})",
                req_id=req_id,
                run_id=run_id,
            )
            db.log_conversation(
                category="wa",
                actor="wa",
                direction="out",
                title=f"Laporan rapi terkirim ke WhatsApp ({res.get('wa_id', '')})",
                detail=formatted,
                status="confirmed",
                req_id=req_id,
                run_id=run_id,
            )
            return _dump({
                "status": "success",
                "wa_id": res.get("wa_id", ""),
                "phone": res.get("phone", ""),
                "formatted_preview": formatted,
                "run_updated": bool(run_row and run_row.get("status") == "paused"),
            })
        finally:
            if owns:
                db.close()

    async def _confirm_node(args: dict[str, Any]) -> str:
        import asyncio

        run_id = str(args.get("run_id") or "").strip()
        nd_target = str(args.get("nd_id") or args.get("node") or "").strip()
        verified = bool(args.get("verified", True))
        note = str(args.get("note") or "").strip()
        extracted_data = str(args.get("extracted_data") or "").strip()
        if not run_id:
            return _dump({"status": "error", "message": "Sebutkan 'run_id' yang ingin dikonfirmasi."})
        db, runner, _wa, owns = _acquire()
        try:
            res = await asyncio.to_thread(
                runner.verify_and_continue_node,
                run_id,
                nd_target,
                verified=verified,
                extracted_data=extracted_data,
                note=note,
            )
            # Keep the flattened result readable for XiaoZhi: include key continuation fields
            if isinstance(res, dict) and res.get("status") in ("success", "paused", "error", "info"):
                res.setdefault("run", db.get_run(run_id))
                if isinstance(res.get("run"), dict):
                    res["run_summary"] = _format_run_summary(res["run"])
            return _dump(res)
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})
        finally:
            if owns:
                db.close()

    async def _plan_node(args: dict[str, Any]) -> str:
        import asyncio

        run_id = str(args.get("run_id") or "").strip()
        nd_target = str(args.get("nd_id") or args.get("node") or "").strip()
        goal = str(args.get("goal") or "").strip()
        checklist = args.get("checklist")
        if checklist is None:
            checklist = str(args.get("steps") or "")
        done_when = str(args.get("done_when") or "").strip()
        note = str(args.get("note") or "").strip()
        if not run_id:
            return _dump({"status": "error", "message": "Sebutkan 'run_id' yang node-nya ingin direncanakan."})
        db, runner, _wa, owns = _acquire()
        try:
            res = await asyncio.to_thread(
                runner.submit_node_plan,
                run_id,
                nd_target,
                goal=goal,
                checklist=checklist,
                done_when=done_when,
                note=note,
            )
            if isinstance(res, dict) and isinstance(res.get("run"), dict):
                res["run_summary"] = _format_run_summary(res["run"])
            return _dump(res)
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})
        finally:
            if owns:
                db.close()

    async def _resume(args: dict[str, Any]) -> str:
        import asyncio

        run_id = str(args.get("run_id") or "").strip()
        target = str(args.get("target") or "").strip()
        db, runner, _wa, owns = _acquire()
        try:
            res = await asyncio.to_thread(runner.resume_run, run_id=run_id, target=target)
            if isinstance(res, dict) and isinstance(res.get("run"), dict):
                res["run_summary"] = _format_run_summary(res["run"])
            return _dump(res)
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})
        finally:
            if owns:
                db.close()

    async def _jump_node(args: dict[str, Any]) -> str:
        import asyncio
        from src.desktop_app.security import new_id

        run_id = str(args.get("run_id") or "").strip()
        to_node = str(args.get("to_node") or args.get("nd_id") or "").strip()
        confirmed_by_user = bool(args.get("confirmed_by_user", False))
        carried_data = str(args.get("carried_data") or "")
        note = str(args.get("note") or "")
        if not run_id:
            return _dump({"status": "error", "message": "Sebutkan 'run_id' yang ingin dilompati."})
        if not to_node:
            return _dump({"status": "error", "message": "Sebutkan 'to_node' tujuan (nomor node, label, atau nd_id)."})
        db, runner, _wa, owns = _acquire()
        try:
            req_id = new_id("req")
            res = await asyncio.to_thread(
                runner.jump_to_node,
                run_id,
                to_node,
                confirmed_by_user=confirmed_by_user,
                carried_data=carried_data,
                note=note,
                req_id=req_id,
            )
            if isinstance(res, dict) and isinstance(res.get("run"), dict):
                res["run_summary"] = _format_run_summary(res["run"])
            return _dump(res)
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})
        finally:
            if owns:
                db.close()

    async def _stop(args: dict[str, Any]) -> str:
        import asyncio
        from src.desktop_app.automation_ai_executor import stop_delegated_automation

        run_id = str(args.get("run_id") or "").strip()
        try:
            res = await asyncio.to_thread(stop_delegated_automation, run_id)
            return _dump(res)
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _workers(args: dict[str, Any]) -> str:
        from src.desktop_app.automation_ai_executor import list_delegated_jobs, resolve_automation_executor

        db, _runner, _wa, owns = _acquire()
        try:
            cfg = resolve_automation_executor(db)
            jobs = list_delegated_jobs(limit=15)
            running_count = sum(1 for j in jobs if j.get("status") == "running")
            return _dump({
                "status": "success",
                "mode": cfg["mode"],
                "active_executor": cfg["active"],
                "available_executors": cfg["available_executors"],
                "running_jobs_count": running_count,
                "jobs": jobs,
            })
        finally:
            if owns:
                db.close()

    async def _delegate_ai(args: dict[str, Any]) -> str:
        from src.desktop_app.automation_ai_executor import start_delegated_custom_task
        from src.desktop_app.security import new_id

        task = str(args.get("task") or "").strip()
        executor = str(args.get("executor") or "").strip()
        explicit = bool(args.get("user_explicitly_requested", False))
        if not explicit:
            return _dump({
                "status": "blocked",
                "message": "Delegasi AI eksternal di luar Automation HANYA diizinkan jika pengguna secara EKSPLISIT memintanya. Kerjakan tugas ini sendiri secara mandiri atau konfirmasi ke pengguna terlebih dahulu.",
            })
        if not task:
            return _dump({"status": "error", "message": "Isi 'task' dengan tugas yang diminta pengguna."})
        db, _runner, _wa, owns = _acquire()
        try:
            run_id = new_id("run")
            res = start_delegated_custom_task(db, run_id, task, preferred_executor=executor)
            return _dump(res)
        finally:
            if owns:
                db.close()

    add_tool(
        McpTool(
            name="automation.run",
            description="Jalankan automation berdasarkan nomor/nama ('target'). Mendukung eksekusi paralel beberapa automation sekaligus lewat AI Worker (Antigravity, Hermes Agent, OpenCode, Codex, Claude/Gemini CLI, Custom CLI, atau OpenAI API). Gunakan mode='resume' untuk melanjutkan/revisi run_id yang sama, mode='new' untuk tugas baru, dan 'executor' opsional HANYA setelah pengguna mengonfirmasi pindah eksekutor.",
            properties=PropertyList([
                Property("target", PropertyType.STRING),
                Property("mode", PropertyType.STRING, default_value="auto"),
                Property("user_note", PropertyType.STRING, default_value=""),
                Property("executor", PropertyType.STRING, default_value=""),
                Property("max_steps", PropertyType.INTEGER, default_value=0),
                Property("defer_wa", PropertyType.BOOLEAN, default_value=False),
            ]),
            callback=_run,
        )
    )
    add_tool(
        McpTool(
            name="automation.workers",
            description="Lihat daftar semua AI Worker CLI/API yang tersedia di PC ini (Antigravity, Hermes Agent, OpenCode, Codex, dll.) beserta seluruh tugas automation/AI yang sedang berjalan paralel sekaligus.",
            properties=PropertyList([]),
            callback=_workers,
        )
    )
    add_tool(
        McpTool(
            name="automation.delegate_ai",
            description="Kirim tugas di LUAR Automation ke AI Worker eksternal (Hermes, Antigravity, OpenCode, Codex, dll.). PENTING: JANGAN panggil tool ini sendiri! HANYA boleh dipanggil jika pengguna secara EKSPLISIT meminta menyuruh AI agent eksternal (wajib user_explicitly_requested=true). Jika pengguna tidak meminta, kerjakan sendiri secara mandiri.",
            properties=PropertyList([
                Property("task", PropertyType.STRING),
                Property("executor", PropertyType.STRING, default_value=""),
                Property("user_explicitly_requested", PropertyType.BOOLEAN, default_value=False),
            ]),
            callback=_delegate_ai,
        )
    )
    add_tool(
        McpTool(
            name="automation.stop",
            description="Hentikan AI Worker Automation (Antigravity CLI / OpenCode CLI / OpenAI API) yang sedang berjalan di latar belakang. Setelah dihentikan, pengguna bisa memanggil automation.run(target=..., mode='resume', user_note='...') untuk melanjutkan atau merevisi run_id yang sama, atau mode='new' untuk mulai dari awal.",
            properties=PropertyList([
                Property("run_id", PropertyType.STRING, default_value=""),
            ]),
            callback=_stop,
        )
    )
    add_tool(
        McpTool(
            name="automation.status",
            description="Cek progres & bukti keberhasilan satu eksekusi automation: sedang di node mana, node mana selesai/gagal/paused, penyebab gagal, dan saran perbaikan. Arg opsional: 'run_id' atau 'target' (nomor/nama automation).",
            properties=PropertyList([
                Property("run_id", PropertyType.STRING, default_value=""),
                Property("target", PropertyType.STRING, default_value=""),
            ]),
            callback=_status,
        )
    )
    add_tool(
        McpTool(
            name="automation.retry",
            description="Ulangi/lanjutkan riwayat run yang sudah ada (paused/error/cancelled) mulai dari node tertentu, ATAU lewati node sulit dengan 'skip_node'. Arg opsional: 'run_id', 'from_node', 'skip_node', 'max_steps'. MENG-UPGRADE baris run_id yang sama tanpa duplikat.",
            properties=PropertyList([
                Property("run_id", PropertyType.STRING, default_value=""),
                Property("from_node", PropertyType.STRING, default_value=""),
                Property("skip_node", PropertyType.STRING, default_value=""),
                Property("max_steps", PropertyType.INTEGER, default_value=0),
            ]),
            callback=_retry,
        )
    )
    add_tool(
        McpTool(
            name="automation.confirm_node",
            description="Fase VERIFIKASI: kirim hasil nyata node (extracted_data) setelah dikerjakan sesuai plan & prompt. verified=true → node dihijaukan, engine OTOMATIS melanjutkan ke node berikutnya (mengembalikan phase/directive baru). verified=false → node tidak dihijaukan (tetap paused, bisa ulangi node / node sebelumnya). extracted_data wajib hasil nyata (bukan snapshot mentah / kalimat prompt).",
            properties=PropertyList([
                Property("run_id", PropertyType.STRING),
                Property("nd_id", PropertyType.STRING),
                Property("verified", PropertyType.BOOLEAN, default_value=True),
                Property("note", PropertyType.STRING, default_value=""),
                Property("extracted_data", PropertyType.STRING, default_value=""),
            ]),
            callback=_confirm_node,
        )
    )
    add_tool(
        McpTool(
            name="automation.plan_node",
            description="Fase PAHAMI: wajib dipanggil saat automation berhenti di phase 'needs_ai_plan'. Tulis rencana singkat pemahaman node: goal (apa yang harus tercapai), checklist (langkah konkret, pisah baris/titik-koma/koma), done_when (bukti apa yang membuktikan node selesai). Setelah ini phase berubah jadi needs_ai_action — kerjakan checklist via ego.* lalu automation.confirm_node(verified=true, extracted_data=...).",
            properties=PropertyList([
                Property("run_id", PropertyType.STRING),
                Property("nd_id", PropertyType.STRING, default_value=""),
                Property("goal", PropertyType.STRING),
                Property("checklist", PropertyType.STRING, default_value=""),
                Property("done_when", PropertyType.STRING),
                Property("note", PropertyType.STRING, default_value=""),
            ]),
            callback=_plan_node,
        )
    )
    add_tool(
        McpTool(
            name="automation.resume",
            description="Ambil posisi terakhir automation yang paused/running dari DB (tahan sesi putus / reconnect): mengembalikan phase, node aktif, directive, plan, daftar step, dan next_actions_for_ai. Panggil di awal sesi / saat user bilang 'lanjut' sebelum memulai automation baru.",
            properties=PropertyList([
                Property("run_id", PropertyType.STRING, default_value=""),
                Property("target", PropertyType.STRING, default_value=""),
            ]),
            callback=_resume,
        )
    )
    add_tool(
        McpTool(
            name="automation.jump_node",
            description="Lompat langsung dari posisi sekarang ke node tujuan ('to_node', mis. dari Node 1 langsung ke Node 3 /pdf atau Node 4 WhatsApp). HANYA gunakan jika user meminta langsung atau sudah menjawab YA setelah ditanya! Wajib isi confirmed_by_user=true bila user setuju.",
            properties=PropertyList([
                Property("run_id", PropertyType.STRING),
                Property("to_node", PropertyType.STRING),
                Property("confirmed_by_user", PropertyType.BOOLEAN, default_value=False),
                Property("carried_data", PropertyType.STRING, default_value=""),
                Property("note", PropertyType.STRING, default_value=""),
            ]),
            callback=_jump_node,
        )
    )
    add_tool(
        McpTool(
            name="automation.send_wa",
            description="Kirim laporan teks rapi (dan opsional file_id dari Output XiaoDesk) ke 1 nomor WhatsApp pengguna yang sudah terhubung (output-only). Kirim HANYA SEKALI setelah seluruh tugas selesai dibaca & node dikonfirmasi lewat automation.confirm_node. Tulis isi laporannya saja (tanpa header/footer '_Dikirim otomatis oleh XiaoDesk_') dan pakai *satu bintang* untuk tebal (bukan **).",
            properties=PropertyList([
                Property("message", PropertyType.STRING, default_value=""),
                Property("title", PropertyType.STRING, default_value="Laporan XiaoDesk"),
                Property("file_id", PropertyType.STRING, default_value=""),
                Property("run_id", PropertyType.STRING, default_value=""),
            ]),
            callback=_send_wa,
        )
    )
