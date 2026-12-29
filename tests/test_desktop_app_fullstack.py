"""Full-stack verification suite for XiaoDesk Desktop Studio (all 8 menus & backend modules)."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from src.desktop_app.api_server import DesktopAppState, start_desktop_api
from src.desktop_app.database import XiaoDeskDatabase
from src.desktop_app.doc_skills import SUPPORTED_SKILLS, generate_document, read_pdf_text
from src.desktop_app.monitor import (
    clean_preview_screenshots,
    collect_runtime_metrics,
    collect_storage_report,
)
from src.desktop_app.security import (
    ID_PREFIXES,
    MAX_NODE_PROMPT_CHARS,
    clamp_prompt,
    decrypt_secret,
    encrypt_secret,
    new_id,
    resolve_whitelisted_path,
    sanitize_filename,
)
from src.desktop_app.wa_client import WaBridgeClient
from src.desktop_app.workflow_engine import WorkflowRunner, topological_order


class _FakeEgo:
    async def open_url(self, url, space="xiaovox", reuse_existing=True, bring_to_front=False, **kwargs):
        return {
            "status": "success",
            "title": "Demo Page",
            "url": url,
            "space": space,
            "reused_existing": False,
            "snapshot": "Heading Demo\nBaris ringkasan contoh.",
        }

    async def list_spaces(self):
        return {"status": "success", "spaces": [{"index": 1, "id": 0, "name": "test-space", "ownership": "user", "recentTabTitles": ["Tab A"]}]}

    async def list_profiles(self):
        return {"status": "success", "profiles": [{"id": "Profile 6", "name": "Akun Utama", "email": "demo@gmail.com", "isDefault": True, "display_label": "Akun Utama — demo@gmail.com (Profile 6)"}]}

    async def focus_space(self, space, page_label="", snapshot=False, bring_to_front=True):
        return {"status": "success", "space": space}

    async def dismiss_notifications(self, space="xiaovox", page_label="p1", close_popup_tabs=False, suppress_permissions=True, native_ui=True):
        return {"status": "success", "space": space, "page_label": page_label, "dismissed_count": 2, "actions": [{"layer": "js_dialog"}, {"layer": "dom_close_click"}], "message": "Berhasil membersihkan 2 notifikasi/popup pengganggu."}

    async def close_space(self, space, confirm_close_user_tabs=False):
        if not confirm_close_user_tabs:
            return {"status": "confirmation_required", "message": "Space masih berisi tab pengguna."}
        return {"status": "success", "closed": space}

    async def screenshot(self, space="xiaovox", page_label="p1", filename="", full_page=False):
        return {"status": "error", "message": "Mocked screenshot"}


class _FakeConnectedWa:
    def __init__(self, db: XiaoDeskDatabase) -> None:
        self._db = db
        self.sent: list[dict] = []

    def send_output(self, *, caption="", file_path="", file_id="", req_id="", run_id=""):
        self.sent.append({"caption": caption, "file_path": file_path, "file_id": file_id})
        wa_id = self._db.record_wa_delivery(
            kind="document" if file_path else "text",
            status="sent",
            recipient_phone="6281234567890",
            caption=caption,
            file_id=file_id,
            file_path=file_path,
            req_id=req_id,
            run_id=run_id,
        )
        return {"status": "success", "wa_id": wa_id, "phone": "6281234567890"}

    def shutdown(self) -> None:
        pass


class TestSecurity(unittest.TestCase):
    def test_prefixed_ids(self) -> None:
        for prefix in ID_PREFIXES:
            val = new_id(prefix)
            self.assertRegex(val, rf"^{prefix}_[0-9a-f]{{8}}$")
        self.assertTrue(new_id("unknown").startswith("req_"))

    def test_dpapi_roundtrip(self) -> None:
        secret = "sk-test-super-secret-token-987654"
        enc = encrypt_secret(secret)
        self.assertNotEqual(enc, secret)
        self.assertNotIn("super-secret", enc)
        self.assertEqual(decrypt_secret(enc), secret)
        self.assertEqual(encrypt_secret(""), "")
        self.assertEqual(decrypt_secret(""), "")

    def test_prompt_clamp_and_filename_sanitize(self) -> None:
        long_txt = "A" * (MAX_NODE_PROMPT_CHARS + 120)
        self.assertEqual(len(clamp_prompt(long_txt)), MAX_NODE_PROMPT_CHARS)
        safe = sanitize_filename("../../evil:file*name?.docx", ext=".pdf")
        self.assertTrue(safe.endswith(".pdf"))
        self.assertNotIn("..", safe)
        self.assertNotIn("/", safe)
        self.assertNotIn("\\", safe)

    def test_whitelist_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            allowed = root / "allowed"
            allowed.mkdir()
            ok_file = allowed / "catatan.txt"
            ok_file.write_text("halo", encoding="utf-8")
            secret_file = root / "config.json"
            secret_file.write_text('{"mcp_endpoint": "wss://secret"}', encoding="utf-8")

            self.assertEqual(resolve_whitelisted_path(str(ok_file), [allowed]), ok_file.resolve())
            self.assertEqual(resolve_whitelisted_path("catatan.txt", [allowed]), ok_file.resolve())
            with self.assertRaises(ValueError):
                resolve_whitelisted_path(str(allowed / ".." / "config.json"), [allowed])
            with self.assertRaises(ValueError):
                resolve_whitelisted_path(str(secret_file), [allowed])


class TestDatabaseAndFTS5(unittest.TestCase):
    def test_schema_cascade_fts_update_delete_and_trace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db = XiaoDeskDatabase(db_path)
            try:
                # Seeded demo workflow exists and fits cleanly on canvas
                wfs = db.list_workflows()
                self.assertEqual(len(wfs), 1)
                self.assertEqual(wfs[0]["wf_id"], "wf_demo0001")

                # DPAPI secret roundtrip inside settings table
                db.set_setting("llm_api_key", "sk-secret-123456", is_secret=True)
                self.assertEqual(db.get_setting("llm_api_key"), "sk-secret-123456")
                raw_conn = sqlite3.connect(str(db_path))
                raw_val = raw_conn.execute("SELECT value FROM settings WHERE key='llm_api_key'").fetchone()[0]
                raw_conn.close()
                self.assertNotIn("sk-secret", raw_val)

                # FTS5 insert, search, update, AND delete (verifies content='' bug is fixed!)
                out_file = Path(tmp) / "laporan_keuangan.pdf"
                out_file.write_bytes(b"%PDF-1.4 dummy")
                rec = db.upsert_file(out_file, category="PDF", req_id="req_abc00001", notes="Ringkasan kuartal empat")
                self.assertTrue(rec["file_id"].startswith("file_"))
                self.assertEqual(len(db.search_files("laporan")), 1)
                self.assertEqual(len(db.search_files("kuartal")), 1)

                # Update notes and confirm old term no longer matches & new term matches
                db.upsert_file(out_file, category="PDF", notes="Anggaran tahunan baru")
                self.assertEqual(len(db.search_files("anggaran")), 1)
                self.assertEqual(len(db.search_files("kuartal")), 0)

                # Workflow save + FK cascade delete
                wf = db.save_workflow(
                    name="Test Flow",
                    nodes=[
                        {"nd_id": "nd_t1", "node_type": "folder", "label": "Baca", "config": {"path": str(tmp)}, "prompt": "List"},
                        {"nd_id": "nd_t2", "node_type": "skill", "label": "PDF", "skill": "/pdf", "prompt": "Buat PDF"},
                    ],
                    edges=[{"ed_id": "ed_t1", "source_nd_id": "nd_t1", "target_nd_id": "nd_t2"}],
                )
                run_id = db.create_run(wf["wf_id"], req_id="req_abc00001")
                stp_id = db.record_run_step(run_id=run_id, nd_id="nd_t1", node_type="folder", label="Baca", status="success", req_id="req_abc00001")
                db.finish_run(run_id, status="success", summary="ok", duration_ms=15)
                wa_id = db.record_wa_delivery(kind="document", status="sent", req_id="req_abc00001", run_id=run_id, file_id=rec["file_id"], caption="Laporan")
                log_id = db.log_tool("test.secret", status="error", error="token=supersecret999&foo=1", req_id="req_abc00001", run_id=run_id)
                db.log_request("req_abc00001", "POST", "/api/workflows/test/run", 200, 42)

                # Secret redaction in logs
                logs = db.list_recent_logs(only_failed=True)
                self.assertNotIn("supersecret999", logs["tool_logs"][0]["error"])

                # Trace by req_id links everything!
                tr = db.trace_id("req_abc00001")
                self.assertTrue(tr["found"])
                self.assertEqual(len(tr["requests"]), 1)
                self.assertEqual(len(tr["runs"]), 1)
                self.assertEqual(len(tr["steps"]), 1)
                self.assertEqual(tr["steps"][0]["stp_id"], stp_id)
                self.assertEqual(tr["tool_logs"][0]["log_id"], log_id)
                self.assertEqual(tr["files"][0]["file_id"], rec["file_id"])
                self.assertEqual(tr["wa_deliveries"][0]["wa_id"], wa_id)

                # Delete file removes it from FTS5 too
                self.assertIsNotNone(db.delete_file_record(rec["file_id"]))
                self.assertEqual(len(db.search_files("anggaran")), 0)

                # Delete workflow cascades nodes, edges, runs, steps
                self.assertTrue(db.delete_workflow(wf["wf_id"]))
                self.assertEqual(db.counts_summary()["runs"], 0)

                # Maintenance: prune + vacuum
                self.assertEqual(db.prune_old_logs(days=30), 0)
                vac = db.vacuum()
                self.assertIn("after_bytes", vac)
            finally:
                db.close()


class TestDocSkillsAndMonitor(unittest.TestCase):
    def test_all_six_slash_skills(self) -> None:
        self.assertEqual(SUPPORTED_SKILLS, ("/pdf", "/docx", "/xlsx", "/pptx", "/md", "/txt"))
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "Output"
            sample_md = (
                "# Ringkasan Rapat\n\n"
                "| Produk | Harga | Qty |\n"
                "| --- | --- | --- |\n"
                "| Pulpen | 500 | 10 |\n"
                "| Buku | 5000 | 4 |\n\n"
                "## Tindak Lanjut\n- Kirim PDF ke WhatsApp\n- Simpan ke arsip lokal\n"
            )
            generated: dict[str, Path] = {}
            for skill in SUPPORTED_SKILLS:
                p = generate_document(
                    skill,
                    content=sample_md,
                    output_dir=out_dir,
                    title="Laporan Uji Lengkap",
                    prompt_note="Pengujian 6 skill",
                )
                self.assertTrue(p.is_file(), f"{skill} tidak membuat file")
                self.assertGreater(p.stat().st_size, 50, f"{skill} file terlalu kecil")
                generated[skill] = p

            pdf_text = read_pdf_text(generated["/pdf"])
            self.assertIn("Laporan Uji Lengkap", pdf_text)
            self.assertIn("Ringkasan Rapat", pdf_text)

            with self.assertRaises(ValueError):
                generate_document("/exe", content="no", output_dir=out_dir)

            # Monitor report + screenshot cleanup
            shot_dir = out_dir / "Screenshots"
            shot_dir.mkdir(parents=True, exist_ok=True)
            (shot_dir / "old_preview.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
            db = XiaoDeskDatabase(Path(tmp) / "mon.db")
            try:
                rt = collect_runtime_metrics()
                self.assertGreater(rt["ram_total_bytes"], 0)
                self.assertGreater(rt["disk_total_bytes"], 0)
                rep = collect_storage_report(
                    hub_dir=Path(tmp),
                    output_dir=out_dir,
                    vault_dir=Path(tmp) / "Vault",
                    log_dir=Path(tmp) / "Logs",
                    db=db,
                )
                self.assertGreater(rep["xiaodesk_total_bytes"], 0)
                self.assertTrue(rep["largest_files"])
                self.assertTrue(rep["top_file_types"])
                cleaned = clean_preview_screenshots(out_dir, max_age_hours=0)
                self.assertEqual(cleaned["deleted_files"], 1)
            finally:
                db.close()


class TestWorkflowEngine(unittest.TestCase):
    def test_topological_order_and_cycle_rejection(self) -> None:
        nodes = [
            {"nd_id": "a", "pos_x": 0, "pos_y": 0},
            {"nd_id": "b", "pos_x": 100, "pos_y": 0},
            {"nd_id": "c", "pos_x": 200, "pos_y": 0},
        ]
        ordered = topological_order(nodes, [{"source_nd_id": "a", "target_nd_id": "b"}, {"source_nd_id": "b", "target_nd_id": "c"}])
        self.assertEqual([n["nd_id"] for n in ordered], ["a", "b", "c"])
        with self.assertRaises(ValueError):
            topological_order(nodes, [{"source_nd_id": "a", "target_nd_id": "b"}, {"source_nd_id": "b", "target_nd_id": "a"}])

    def test_dag_execution_folder_prompt_pdf_wa(self) -> None:
        import asyncio
        from src.mcp.mcp_server import McpServer

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "Output"
            out_dir.mkdir()
            src_file = out_dir / "catatan.txt"
            src_file.write_text("Hasil riset pasar minggu ini.", encoding="utf-8")

            db = XiaoDeskDatabase(root / "wf.db")
            try:
                fake_ego = _FakeEgo()
                real_wa = WaBridgeClient(auth_dir=root / "wa_auth", db=db)
                runner_disc = WorkflowRunner(db=db, output_dir=out_dir, ego_service=fake_ego, wa_client=real_wa)
                wf = db.save_workflow(
                    name="Folder -> Prompt -> PDF -> WA",
                    nodes=[
                        {"nd_id": "nd_1", "node_type": "folder", "label": "Baca", "config": {"path": str(src_file)}, "prompt": "Ambil isi"},
                        {"nd_id": "nd_2", "node_type": "prompt", "label": "Olahan", "prompt": "Ringkas singkat"},
                        {"nd_id": "nd_3", "node_type": "skill", "label": "PDF", "skill": "/pdf", "config": {"title": "Hasil DAG"}, "prompt": "Jadikan PDF"},
                        {"nd_id": "nd_4", "node_type": "wa", "label": "Kirim WA", "prompt": "Lampiran laporan"},
                    ],
                    edges=[
                        {"source_nd_id": "nd_1", "target_nd_id": "nd_2"},
                        {"source_nd_id": "nd_2", "target_nd_id": "nd_3"},
                        {"source_nd_id": "nd_3", "target_nd_id": "nd_4"},
                    ],
                )
                # Orchestrator: folder auto-runs, prompt node WITHOUT BYOK pauses for AI plan (no junk output!)
                r1 = runner_disc.run_workflow_sync(wf["wf_id"], req_id="req_wf000001")
                self.assertEqual(r1["status"], "paused")
                self.assertEqual(r1["phase"], "needs_ai_plan")
                self.assertEqual(r1["pending_nd_id"], "nd_2")
                self.assertEqual(r1["run"]["completed_nodes"], 1)
                self.assertEqual(len(db.list_runs()), 1)
                self.assertEqual(len(db.list_wa_deliveries()), 0)
                run_id = r1["run_id"]

                # confirm_node before plan_node must be rejected
                rej = runner_disc.verify_and_continue_node(run_id, "nd_2", verified=True, extracted_data="Ringkasan riset nyata.")
                self.assertEqual(rej["status"], "error")
                self.assertIn("plan_node", rej["message"])

                # Phase PAHAMI: plan_node stores goal/checklist/done_when → phase needs_ai_action
                p2 = runner_disc.submit_node_plan(
                    run_id,
                    "nd_2",
                    goal="Merangkum isi catatan riset",
                    checklist="baca isi file\nsusun ringkasan singkat",
                    done_when="ringkasan nyata berdasarkan isi file tersedia",
                )
                self.assertEqual(p2["status"], "success")
                self.assertEqual(p2["phase"], "needs_ai_action")
                self.assertEqual(len(p2["plan"]["checklist"]), 2)

                # Lazy output (echo prompt) rejected
                lazy = runner_disc.verify_and_continue_node(run_id, "nd_2", verified=True, extracted_data="Ringkas singkat")
                self.assertEqual(lazy["status"], "error")
                self.assertIn("ditolak", lazy["message"])

                # Phase VERIFIKASI: verified=true stores real data and AUTO-CONTINUES to node 3 → pauses needs_ai_plan
                r_next = runner_disc.verify_and_continue_node(
                    run_id,
                    "nd_2",
                    verified=True,
                    extracted_data="Ringkasan: riset pasar minggu ini menunjukkan kebutuhan pasar naik 12%.",
                    note="Sudah diverifikasi terhadap isi file.",
                )
                self.assertEqual(r_next["status"], "paused")
                self.assertEqual(r_next["phase"], "needs_ai_plan")
                self.assertEqual(r_next["pending_nd_id"], "nd_3")

                # Node 3 (/pdf without BYOK): plan → confirm with real content → engine creates PDF & continues to WA defer
                p3 = runner_disc.submit_node_plan(
                    run_id,
                    "nd_3",
                    goal="Membuat laporan PDF dari ringkasan",
                    checklist=["susun isi laporan", "konfirmasi hasil siap dibuat PDF"],
                    done_when="PDF berisi laporan nyata (bukan snapshot mentah)",
                )
                self.assertEqual(p3["status"], "success")
                r_wa = runner_disc.verify_and_continue_node(
                    run_id,
                    "nd_3",
                    verified=True,
                    extracted_data="Laporan Riset Pasar\n\n• Kebutuhan pasar naik 12%\n• Rekomendasi: tambah kapasitas produksi",
                    note="Isi laporan final siap PDF.",
                )
                self.assertEqual(r_wa["status"], "paused")
                self.assertEqual(r_wa["phase"], "waiting_wa_report")
                self.assertEqual(r_wa["pending_wa_nd_id"], "nd_4")
                steps_so_far = {s["nd_id"]: s for s in r_wa["run"]["steps"]}
                self.assertEqual(steps_so_far["nd_2"]["status"], "success")
                self.assertEqual(steps_so_far["nd_3"]["status"], "success")
                self.assertEqual(steps_so_far["nd_3"]["proof"]["kind"], "document")
                pdf_path = steps_so_far["nd_3"]["output_file_path"]
                self.assertTrue(Path(pdf_path).is_file())
                pdf_file_id = steps_so_far["nd_3"]["output_file_id"]

                # Case 1: direct engine WA execution with disconnected WA still reports clear error + wa_id
                wa_node = next(n for n in wf["nodes"] if n["nd_id"] == "nd_4")
                with self.assertRaises(RuntimeError) as ctx:
                    runner_disc._execute_node(
                        node_type="wa",
                        label=wa_node["label"],
                        skill="",
                        config={},
                        prompt=wa_node["prompt"],
                        upstream_text="Ringkasan riset nyata.",
                        upstream_file_id=pdf_file_id,
                        upstream_file_path=pdf_path,
                        req_id="req_waerr01",
                        run_id=run_id,
                    )
                self.assertIn("WhatsApp belum terhubung", str(ctx.exception))
                self.assertEqual(len(db.list_wa_deliveries()), 1)
                self.assertEqual(db.list_wa_deliveries()[0]["status"], "error")

                # Case 2: XiaoZhi sends the READY report via automation.send_wa (prompt echo blocked first!)
                fake_wa = _FakeConnectedWa(db)
                runner_ok = WorkflowRunner(db=db, output_dir=out_dir, ego_service=fake_ego, wa_client=fake_wa)
                srv = McpServer(
                    {"home_dir": str(root / "Hub"), "enabled_namespaces": ["automation"]},
                    automation_runtime_provider=lambda: (db, runner_ok, fake_wa),
                )
                srv.register_tools()

                async def _send_wa_flow():
                    r_blk = await srv.handle_message({
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "automation.send_wa", "arguments": {"run_id": run_id, "message": "Lampiran laporan", "file_id": pdf_file_id}},
                    })
                    blocked = json.loads(r_blk["result"]["content"][0]["text"])
                    self.assertEqual(blocked["status"], "blocked")

                    r_ok = await srv.handle_message({
                        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {
                            "name": "automation.send_wa",
                            "arguments": {
                                "run_id": run_id,
                                "title": "Hasil DAG",
                                "message": "• Riset pasar minggu ini: kebutuhan naik 12%\n• Rekomendasi: tambah kapasitas produksi",
                                "file_id": pdf_file_id,
                            },
                        },
                    })
                    return json.loads(r_ok["result"]["content"][0]["text"])

                sent_res = asyncio.run(_send_wa_flow())
                self.assertEqual(sent_res["status"], "success")
                self.assertTrue(sent_res["run_updated"])
                self.assertEqual(len(db.list_runs()), 1)
                done_run = db.get_run(run_id)
                self.assertEqual(done_run["status"], "success")
                self.assertEqual(done_run["completed_nodes"], 4)
                self.assertEqual(done_run["steps"][3]["proof"]["kind"], "whatsapp")
                self.assertEqual(len(fake_wa.sent), 1)
                self.assertTrue(Path(fake_wa.sent[0]["file_path"]).is_file())
                self.assertTrue(fake_wa.sent[0]["file_id"].startswith("file_"))
                tr = db.trace_id(run_id)
                self.assertEqual(len(tr["files"]), 1)
                self.assertEqual(len(tr["wa_deliveries"]), 2)
                self.assertTrue(any(d["status"] == "sent" for d in tr["wa_deliveries"]))
            finally:
                db.close()

    def test_named_automations_resolver_and_safe_mcp_tools(self) -> None:
        import asyncio
        from src.mcp.mcp_server import McpServer

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {
                "home_dir": str(root / "Hub"),
                "enabled_namespaces": ["automation"],
            }
            srv = McpServer(cfg)
            srv.register_tools()
            names = {t.name for t in srv.tools}
            self.assertEqual(
                names,
                {
                    "automation.list",
                    "automation.run",
                    "automation.status",
                    "automation.retry",
                    "automation.confirm_node",
                    "automation.plan_node",
                    "automation.resume",
                    "automation.jump_node",
                    "automation.send_wa",
                },
            )
            # Explicitly verify XiaoZhi CANNOT create/edit/delete nodes!
            for forbidden in ("automation.create", "automation.add_node", "automation.edit", "automation.delete"):
                self.assertNotIn(forbidden, names)

            # Seed second workflow in the SAME SQLite DB
            db = XiaoDeskDatabase(root / "Hub" / "Data" / "xiaodesk.db")
            try:
                src_file = root / "Hub" / "Output" / "info.txt"
                src_file.parent.mkdir(parents=True, exist_ok=True)
                src_file.write_text("Halo Automation Dua", encoding="utf-8")
                db.save_workflow(
                    name="Buat Ringkasan Pagi",
                    nodes=[
                        {"nd_id": "nd_p1", "node_type": "folder", "label": "Baca Info", "config": {"path": str(src_file)}},
                        {"nd_id": "nd_p2", "node_type": "skill", "label": "Buat TXT", "skill": "/txt", "config": {"title": "Pagi"}},
                    ],
                    edges=[{"source_nd_id": "nd_p1", "target_nd_id": "nd_p2"}],
                )
                wf1, idx1 = db.resolve_workflow_target("automation satu")
                wf2, idx2 = db.resolve_workflow_target("automation 2")
                wf_name, _ = db.resolve_workflow_target("ringkasan pagi")
                self.assertEqual(idx1, 1)
                self.assertEqual(idx2, 2)
                self.assertEqual(wf2["wf_id"], wf_name["wf_id"])
            finally:
                db.close()

            async def _exercise():
                r_list = await srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "automation.list", "arguments": {}}})
                p_list = json.loads(r_list["result"]["content"][0]["text"])
                self.assertEqual(p_list["count"], 2)

                r_run = await srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "automation.run", "arguments": {"target": "automation 2"}}})
                p_run = json.loads(r_run["result"]["content"][0]["text"])
                self.assertEqual(p_run["status"], "success")
                rid = p_run["run"]["run_id"]
                self.assertEqual(p_run["run"]["steps"][1]["proof"]["kind"], "document")

                r_st = await srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "automation.status", "arguments": {"run_id": rid}}})
                p_st = json.loads(r_st["result"]["content"][0]["text"])
                self.assertEqual(p_st["run"]["run_id"], rid)
                self.assertEqual(p_st["run"]["progress"], "2/2 node selesai")

                r_ret = await srv.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "automation.retry", "arguments": {"run_id": rid, "from_node": "2"}}})
                p_ret = json.loads(r_ret["result"]["content"][0]["text"])
                self.assertEqual(p_ret["status"], "success")
                self.assertTrue(p_ret["upgraded_existing_run"])
                self.assertEqual(p_ret["run"]["run_id"], rid)
                self.assertEqual(p_ret["run"]["attempt_count"], 2)

            asyncio.run(_exercise())

    def test_flow_conditions_bridge_lock_and_shared_runtime(self) -> None:
        import asyncio
        from unittest.mock import patch
        from src.utils.bridge_lock import acquire_bridge_lock, get_bridge_lock_info, release_bridge_lock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "Hub" / "Data"
            data_dir.mkdir(parents=True, exist_ok=True)

            # 1. Single-bridge conflict lock
            ok1, info1 = acquire_bridge_lock(data_dir, owner="desktop")
            self.assertTrue(ok1)
            self.assertEqual(info1["owner"], "desktop")
            # Simulate a different live XiaoDesk PID holding the lock
            with patch("src.utils.bridge_lock._is_live_xiaodesk_pid", return_value=True), \
                 patch("src.utils.bridge_lock.os.getpid", return_value=999999):
                ok2, holder = acquire_bridge_lock(data_dir, owner="cli")
                self.assertFalse(ok2)
                self.assertEqual(holder["owner"], "desktop")
            release_bridge_lock(data_dir)
            self.assertIsNone(get_bridge_lock_info(data_dir))

            # 2. Embedded Desktop App shares LIVE (db, runner, wa) with XiaoZhi automation.* + Flow Conditions!
            cfg_path = root / "config.json"
            cfg = {
                "mcp_endpoint": "",
                "home_dir": str(root / "Hub"),
                "enabled_namespaces": ["automation", "memory"],
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            state = DesktopAppState(cfg_path, config=cfg, auto_start_bridge=False)
            try:
                fake_wa = _FakeConnectedWa(state.db)
                state.wa = fake_wa
                state.runner = WorkflowRunner(db=state.db, output_dir=state.hub["output"], ego_service=_FakeEgo(), wa_client=fake_wa)

                src_file = state.hub["output"] / "urgent_note.txt"
                src_file.write_text("URGENT: Laporan Keuangan Q4 siap dikirim.", encoding="utf-8")
                wf = state.db.save_workflow(
                    name="Laporan Bersyarat",
                    nodes=[
                        {"nd_id": "nd_s", "node_type": "folder", "label": "Baca", "config": {"path": str(src_file)}},
                        {"nd_id": "nd_pdf", "node_type": "skill", "label": "PDF Urgent", "skill": "/pdf", "config": {"title": "Urgent Q4"}},
                        {"nd_id": "nd_skip", "node_type": "skill", "label": "TXT Biasa", "skill": "/txt", "config": {"title": "Biasa"}},
                        {"nd_id": "nd_wa", "node_type": "wa", "label": "Kirim WA", "prompt": "Kirim laporan urgent"},
                    ],
                    edges=[
                        {"source_nd_id": "nd_s", "target_nd_id": "nd_pdf", "condition_mode": "contains", "condition_value": "URGENT"},
                        {"source_nd_id": "nd_s", "target_nd_id": "nd_skip", "condition_mode": "not_contains", "condition_value": "URGENT"},
                        {"source_nd_id": "nd_pdf", "target_nd_id": "nd_wa", "condition_mode": "always"},
                    ],
                )

                # Act AS XIAOZHI over JSON-RPC tools/call directly on Desktop's embedded McpServer!
                async def _xiaozhi_turn():
                    r = await state.server.handle_message({
                        "jsonrpc": "2.0", "id": 10, "method": "tools/call",
                        "params": {"name": "automation.run", "arguments": {"target": "laporan bersyarat"}},
                    })
                    return json.loads(r["result"]["content"][0]["text"])

                res = asyncio.run(_xiaozhi_turn())
                # No BYOK → WA is auto-deferred to XiaoZhi handoff (status paused, waiting_wa_report)
                self.assertEqual(res["status"], "paused")
                self.assertEqual(res["phase"], "waiting_wa_report")
                self.assertEqual(res["pending_wa_nd_id"], "nd_wa")
                by_nd = {s["nd_id"]: s for s in res["run"]["steps"]}
                self.assertEqual(by_nd["nd_s"]["status"], "success")
                self.assertEqual(by_nd["nd_pdf"]["status"], "success")
                self.assertEqual(by_nd["nd_pdf"]["proof"]["kind"], "document")
                self.assertEqual(by_nd["nd_skip"]["status"], "skipped")
                self.assertEqual(by_nd["nd_skip"]["proof"]["kind"], "condition_skipped")
                self.assertEqual(by_nd["nd_wa"]["status"], "paused")
                self.assertEqual(len(fake_wa.sent), 0)
                rid = res["run_id"]
                pdf_file_id = by_nd["nd_pdf"]["output_file_id"]

                async def _send_report():
                    r = await state.server.handle_message({
                        "jsonrpc": "2.0", "id": 11, "method": "tools/call",
                        "params": {
                            "name": "automation.send_wa",
                            "arguments": {
                                "run_id": rid,
                                "title": "Laporan Bersyarat",
                                "message": "• Laporan Keuangan Q4 siap dikirim (URGENT)",
                                "file_id": pdf_file_id,
                            },
                        },
                    })
                    return json.loads(r["result"]["content"][0]["text"])

                sent = asyncio.run(_send_report())
                self.assertEqual(sent["status"], "success")
                done_run = state.db.get_run(rid)
                by_nd2 = {s["nd_id"]: s for s in done_run["steps"]}
                self.assertEqual(by_nd2["nd_wa"]["status"], "success")
                self.assertEqual(by_nd2["nd_wa"]["proof"]["kind"], "whatsapp")
                self.assertEqual(done_run["status"], "success")
                # Shared live WA inside Desktop App actually received the PDF!
                self.assertEqual(len(fake_wa.sent), 1)
                self.assertTrue(fake_wa.sent[0]["file_path"].endswith(".pdf"))

                # Bridge API status & invalid URL handling
                httpd, url = start_desktop_api(state, port=0)
                try:
                    req = urllib.request.Request(
                        url.rstrip("/") + "/api/mcp/start",
                        data=json.dumps({"mcp_endpoint": "ftp://invalid"}).encode("utf-8"),
                        method="POST",
                        headers={"X-XiaoDesk-Token": state.session_token, "Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(req, timeout=5.0) as resp:
                        b_res = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(b_res["mcp_bridge"]["state"], "error")
                finally:
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                state.shutdown()

    def test_preflight_paused_max_steps_skip_and_unified_memory(self) -> None:
        import asyncio
        from src.mcp.tools.memory.service import MemoryVaultService

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hub = root / "Hub"
            out_dir = hub / "Output"
            vault_dir = hub / "Riwayat"
            data_dir = hub / "Data"
            out_dir.mkdir(parents=True)
            vault_dir.mkdir(parents=True)
            data_dir.mkdir(parents=True)

            src_file = out_dir / "sumber.txt"
            src_file.write_text("Konten uji bertahap.", encoding="utf-8")

            db = XiaoDeskDatabase(data_dir / "xiaodesk.db")
            try:
                fake_wa = _FakeConnectedWa(db)
                runner = WorkflowRunner(db=db, output_dir=out_dir, ego_service=_FakeEgo(), wa_client=fake_wa, vault_dir=vault_dir)
                wf = db.save_workflow(
                    name="Tahap Bertahap",
                    nodes=[
                        {"nd_id": "nd_1", "node_type": "folder", "label": "Baca", "config": {"path": str(src_file)}},
                        {"nd_id": "nd_2", "node_type": "prompt", "label": "Olah", "prompt": "Ringkas"},
                        {"nd_id": "nd_3", "node_type": "skill", "label": "PDF", "skill": "/pdf", "config": {"title": "Final"}},
                    ],
                    edges=[
                        {"source_nd_id": "nd_1", "target_nd_id": "nd_2"},
                        {"source_nd_id": "nd_2", "target_nd_id": "nd_3"},
                    ],
                )
                # Pre-flight ready (all OK; _FakeConnectedWa has no status() -> defaults ok? No, check explicit blocker with real disconnected WA!)
                disc_wa = WaBridgeClient(auth_dir=root / "wa_disc", db=db)
                pf_disc = WorkflowRunner(db=db, output_dir=out_dir, ego_service=_FakeEgo(), wa_client=disc_wa, vault_dir=vault_dir).preflight_check(wf["wf_id"])
                self.assertTrue(pf_disc["ready"])

                # Run max_steps=1 -> PAUSED after Node 1, asking user about Node 2!
                r_p = runner.run_workflow_sync(wf["wf_id"], req_id="req_pause1", max_steps=1)
                self.assertEqual(r_p["status"], "paused")
                self.assertEqual(r_p["run"]["completed_nodes"], 1)
                self.assertIn("Node 2/3", r_p["ask_user"])

                # Unified memory sees paused automation immediately!
                mem = MemoryVaultService(vault_dir=vault_dir, log_dir=hub / "Log", output_dir=out_dir)
                brief = asyncio.run(mem.get_recent(days=7))
                self.assertEqual(len(brief["pending_automations"]), 1)
                self.assertEqual(brief["pending_automations"][0]["status"], "paused")
                self.assertIn("Tahap Bertahap", brief["suggested_followup"])

                # Skip Node 2 and resume -> finishes Node 3 in SAME run_id!
                r_done = runner.retry_run_sync(r_p["run_id"], skip_node="2", req_id="req_pause2")
                self.assertEqual(r_done["status"], "success")
                self.assertEqual(r_done["run_id"], r_p["run_id"])
                by_nd = {s["nd_id"]: s for s in r_done["run"]["steps"]}
                self.assertEqual(by_nd["nd_2"]["status"], "skipped")
                self.assertEqual(by_nd["nd_2"]["proof"]["kind"], "user_skipped")
                self.assertEqual(by_nd["nd_3"]["status"], "success")

                # Trigger a real node failure -> verify AUTO_LESSONS.md gets updated (deduped)!
                wf_fail = db.save_workflow(
                    name="Uji Pelajaran",
                    nodes=[{"nd_id": "nd_f1", "node_type": "wa", "label": "Kirim WA"}],
                    edges=[],
                )
                runner_disc = WorkflowRunner(db=db, output_dir=out_dir, ego_service=_FakeEgo(), wa_client=disc_wa, vault_dir=vault_dir)
                pf_block = runner_disc.preflight_check(wf_fail["wf_id"])
                self.assertFalse(pf_block["ready"])
                self.assertTrue(any("WhatsApp" in b for b in pf_block["blockers"]))
                # Force a real error node (missing folder path) to trigger AUTO_LESSONS.md (deduped)
                wf_fail2 = db.save_workflow(
                    name="Uji Pelajaran",
                    nodes=[{"nd_id": "nd_f2", "node_type": "folder", "label": "Baca", "config": {"path": str(out_dir / "tidak_ada.txt")}, "prompt": "Baca file"}],
                    edges=[],
                )
                runner_disc.run_workflow_sync(wf_fail2["wf_id"], req_id="req_fail1")
                runner_disc.run_workflow_sync(wf_fail2["wf_id"], req_id="req_fail2")
                lessons_txt = (vault_dir / "lessons" / "AUTO_LESSONS.md").read_text(encoding="utf-8")
                self.assertEqual(lessons_txt.count("Automation: Uji Pelajaran → Baca"), 1)
            finally:
                db.close()


class TestWaBridgeLiveLifecycle(unittest.TestCase):
    def test_bridge_start_auth_reject_status_and_shutdown(self) -> None:
        if not shutil.which("node"):
            self.skipTest("Node.js not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = XiaoDeskDatabase(root / "wa.db")
            client = WaBridgeClient(auth_dir=root / "auth", db=db)
            try:
                ok, msg = client.is_available()
                self.assertTrue(ok, msg)
                started, s_msg = client._ensure_process()
                self.assertTrue(started, s_msg)
                st = client.status()
                self.assertEqual(st["status"], "disconnected")
                self.assertEqual(st["mode"], "output_only_single_number")

                # Verify unauthorized requests without Bearer token return 401
                req = urllib.request.Request(f"http://127.0.0.1:{client._port}/status", method="GET")
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=3.0)
                self.assertEqual(ctx.exception.code, 401)
            finally:
                client.shutdown()
                db.close()


class TestApiServerAllMenus(unittest.TestCase):
    def _req(self, base_url: str, token: str, method: str, path: str, body: dict | None = None, origin: str = ""):
        headers = {}
        if token:
            headers["X-XiaoDesk-Token"] = token
        if origin:
            headers["Origin"] = origin
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(base_url.rstrip("/") + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"raw": raw}
            return exc.code, dict(exc.headers), parsed

    def test_all_eight_menus_auth_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg = {
                "mcp_endpoint": "wss://example.invalid/mcp/?token=secret123",
                "home_dir": str(root / "Hub"),
                "enabled_namespaces": [
                    "desktop", "app", "volume", "dev", "agent",
                    "skills", "memory", "xiaodesk", "automation", "ego", "cli_anything",
                ],
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            state = DesktopAppState(cfg_path, config=cfg)
            state.ego = _FakeEgo()
            state.runner._ego = state.ego
            httpd, url = start_desktop_api(state, port=0)
            tok = state.session_token
            try:
                # 1. Index HTML injects session token and has zero external CDN links
                with urllib.request.urlopen(url, timeout=5.0) as resp:
                    html = resp.read().decode("utf-8")
                self.assertIn(tok, html)
                self.assertNotIn("https://cdn", html)
                self.assertNotIn("unpkg.com", html)

                # 2. Security: missing token & spoofed Origin rejected with 401
                code, _, _ = self._req(url, "", "GET", "/api/overview")
                self.assertEqual(code, 401)
                code, _, _ = self._req(url, tok, "GET", "/api/overview", origin="https://evil.example")
                self.assertEqual(code, 401)

                # 3. Dashboard overview
                code, hdrs, data = self._req(url, tok, "GET", "/api/overview")
                self.assertEqual(code, 200)
                self.assertTrue(hdrs.get("X-Request-Id", "").startswith("req_"))
                self.assertEqual(data["total_tools"], 99)
                self.assertTrue(data["mcp_configured"])
                self.assertNotIn("secret123", data["mcp_preview"])

                # 4. Live metrics & Storage
                code, _, data = self._req(url, tok, "GET", "/api/metrics/live")
                self.assertEqual(code, 200)
                self.assertIn("ram_app_bytes", data["runtime"])
                code, _, data = self._req(url, tok, "GET", "/api/storage")
                self.assertEqual(code, 200)
                self.assertIn("categories", data)

                # Confirmation guard on storage cleanup
                code, _, data = self._req(url, tok, "POST", "/api/storage/cleanup", {"action": "vacuum", "confirm": False})
                self.assertEqual(code, 400)
                self.assertEqual(data["status"], "confirmation_required")
                code, _, data = self._req(url, tok, "POST", "/api/storage/cleanup", {"action": "vacuum", "confirm": True})
                self.assertEqual(code, 200)

                # 5. Files & Docs CRUD + FTS5 + confirmation guard
                code, _, doc_res = self._req(url, tok, "POST", "/api/docs/create", {"skill": "/pdf", "title": "API Uji PDF", "content": "Konten uji FTS"})
                self.assertEqual(code, 200)
                fid = doc_res["file"]["file_id"]
                req_id = doc_res["req_id"]

                code, _, search_res = self._req(url, tok, "GET", "/api/files?q=API")
                self.assertEqual(code, 200)
                self.assertTrue(any(f["file_id"] == fid for f in search_res["files"]))

                code, _, data = self._req(url, tok, "POST", "/api/files/delete", {"file_id": fid, "confirm": False})
                self.assertEqual(code, 400)
                self.assertEqual(data["status"], "confirmation_required")

                # 6. WA whitelist guard: refuse sending config.json outside Output/
                code, _, data = self._req(url, tok, "POST", "/api/wa/send", {"file_path": str(cfg_path)})
                self.assertEqual(code, 400)
                self.assertIn("Akses ditolak", data["message"])

                code, _, data = self._req(url, tok, "GET", "/api/wa/status")
                self.assertEqual(code, 200)
                self.assertIn("wa", data)

                # 7. Automation CRUD + run + malformed path guard
                code, _, data = self._req(url, tok, "GET", "/api/workflows/")
                self.assertEqual(code, 400)
                code, _, data = self._req(url, tok, "POST", "/api/workflows/wf_nonexistent/run", {"sync": True})
                self.assertEqual(code, 404)

                code, _, created = self._req(url, tok, "POST", "/api/workflows", {
                    "name": "API DAG Test",
                    "nodes": [
                        {
                            "nd_id": "nd_a",
                            "node_type": "url",
                            "label": "Web",
                            "config": {
                                "url": "https://example.com",
                                "login_email": "api@gmail.com",
                                "login_password": "ApiSecret#99",
                            },
                            "prompt": "Baca",
                        },
                        {"nd_id": "nd_b", "node_type": "skill", "label": "Word", "skill": "/docx", "config": {"title": "Hasil Web"}, "prompt": "Simpan Word"},
                    ],
                    "edges": [{"source_nd_id": "nd_a", "target_nd_id": "nd_b"}],
                })
                self.assertEqual(code, 200)
                wf_id = created["workflow"]["wf_id"]
                self.assertNotIn("ApiSecret#99", json.dumps(created))
                self.assertTrue(created["workflow"]["nodes"][0]["config"]["has_login_password"])
                self.assertEqual(created["workflow"]["nodes"][0]["config"]["login_email"], "api@gmail.com")
                code, _, wf_got = self._req(url, tok, "GET", f"/api/workflows/{wf_id}")
                self.assertEqual(code, 200)
                self.assertNotIn("ApiSecret#99", json.dumps(wf_got))
                self.assertTrue(wf_got["workflow"]["nodes"][0]["config"]["has_login_password"])

                code, _, run_res = self._req(url, tok, "POST", f"/api/workflows/{wf_id}/run", {"sync": True})
                self.assertEqual(code, 200)
                # URL prompt "Baca" needs browser action → orchestrator pauses for AI plan (not false success!)
                self.assertEqual(run_res["status"], "paused")
                self.assertEqual(run_res["phase"], "needs_ai_plan")
                api_run_id = run_res["run_id"]
                self.assertEqual(run_res["pending_nd_id"], "nd_a")

                # Simulate XiaoZhi orchestrator loop: plan + confirm node A → node B pauses, then completes
                p_a = state.runner.submit_node_plan(
                    api_run_id, "nd_a", goal="Membaca halaman web", checklist=["baca halaman", "catat isi"], done_when="isi halaman tercatat"
                )
                self.assertEqual(p_a["phase"], "needs_ai_action")
                c_a = state.runner.verify_and_continue_node(
                    api_run_id, "nd_a", verified=True, extracted_data="Isi halaman example.com: Domain contoh untuk dokumentasi."
                )
                self.assertEqual(c_a["status"], "paused")
                self.assertEqual(c_a["phase"], "needs_ai_plan")
                p_b = state.runner.submit_node_plan(
                    api_run_id, "nd_b", goal="Menyimpan Word", checklist=["susun isi", "buat docx"], done_when="file docx berisi isi nyata"
                )
                self.assertEqual(p_b["phase"], "needs_ai_action")
                c_b = state.runner.verify_and_continue_node(
                    api_run_id, "nd_b", verified=True, extracted_data="Dokumen Hasil Web: Domain contoh untuk dokumentasi."
                )
                self.assertEqual(c_b["status"], "success")
                self.assertTrue(c_b["confirmed"])

                code, _, runs_res = self._req(url, tok, "GET", f"/api/workflows/{wf_id}/runs")
                self.assertEqual(code, 200)
                self.assertEqual(len(runs_res["runs"]), 1)
                self.assertEqual(runs_res["runs"][0]["run_id"], api_run_id)

                # Single run detail & in-place retry via REST API
                code, _, det = self._req(url, tok, "GET", f"/api/runs/{api_run_id}")
                self.assertEqual(code, 200)
                self.assertEqual(det["run"]["attempt_count"], 2)

                code, _, ret = self._req(url, tok, "POST", f"/api/runs/{api_run_id}/retry", {"from_node": "2", "sync": True})
                self.assertEqual(code, 200)
                self.assertEqual(ret["run_id"], api_run_id)
                # Retry from node 2 pauses again for AI plan (no BYOK) — attempt count incremented in place
                self.assertEqual(ret["run"]["attempt_count"], 3)
                code, _, runs_after = self._req(url, tok, "GET", f"/api/workflows/{wf_id}/runs")
                self.assertEqual(len(runs_after["runs"]), 1)

                code, _, _ = self._req(url, tok, "DELETE", f"/api/workflows/{wf_id}")
                self.assertEqual(code, 200)
                code, _, _ = self._req(url, tok, "DELETE", f"/api/workflows/{wf_id}")
                self.assertEqual(code, 404)

                # 8. Ego Lite spaces, Memory, Logs, Trace-by-ID
                code, _, data = self._req(url, tok, "GET", "/api/ego/spaces")
                self.assertEqual(code, 200)
                self.assertEqual(len(data["spaces"]), 1)
                code, _, prof_data = self._req(url, tok, "GET", "/api/ego/profiles")
                self.assertEqual(code, 200)
                self.assertEqual(prof_data["profiles"][0]["id"], "Profile 6")

                # Version & conditional update API guards
                code, _, upd = self._req(url, tok, "GET", "/api/update/check")
                self.assertEqual(code, 200)
                self.assertIn("current_version", upd)
                self.assertIn("update_available", upd)
                code, _, upd_guard = self._req(url, tok, "POST", "/api/update/apply", {"confirm": False})
                self.assertEqual(code, 400)
                self.assertEqual(upd_guard["status"], "confirmation_required")
                code, _, data = self._req(url, tok, "POST", "/api/ego/close", {"space": "test-space", "confirm_close_user_tabs": False})
                self.assertEqual(data["status"], "confirmation_required")
                code, _, dis_res = self._req(url, tok, "POST", "/api/ego/dismiss-notifications", {"space": "test-space", "close_popup_tabs": True})
                self.assertEqual(code, 200)
                self.assertEqual(dis_res["dismissed_count"], 2)

                code, _, data = self._req(url, tok, "GET", "/api/memory")
                self.assertEqual(code, 200)
                code, _, data = self._req(url, tok, "GET", "/api/logs")
                self.assertEqual(code, 200)
                code, _, tr = self._req(url, tok, "GET", f"/api/trace?id={req_id}")
                self.assertEqual(code, 200)
                self.assertTrue(tr["found"])

                # 9. Delete file now with confirm=True
                code, _, _ = self._req(url, tok, "POST", "/api/files/delete", {"file_id": fid, "confirm": True})
                self.assertEqual(code, 200)

                # 10. Real features: CLI log sync, folder presets, ICO icon, emergency stop, ext chips
                log_dir = state.hub["logs"]
                log_dir.mkdir(parents=True, exist_ok=True)
                (log_dir / "tool_calls.jsonl").write_text(
                    json.dumps({"ts": "2026-12-29 09:00:00", "tool": "ego.open", "status": "success", "duration_ms": 210, "summary": "Shopee", "error": ""}) + "\n",
                    encoding="utf-8",
                )
                code, _, data = self._req(url, tok, "GET", "/api/logs")
                self.assertEqual(code, 200)
                self.assertTrue(any(l["run_id"] == "cli_xiaozhi" and l["tool_name"] == "ego.open" for l in data["tool_logs"]))
                # Re-sync must not duplicate!
                self.assertEqual(state.db.sync_cli_tool_logs(log_dir), 0)

                code, _, data = self._req(url, tok, "GET", "/api/presets/folders")
                self.assertEqual(code, 200)
                self.assertTrue(any(f["label"] == "Output XiaoDesk" for f in data["folders"]))

                code, _, data = self._req(url, tok, "POST", "/api/emergency-stop", {})
                self.assertEqual(code, 200)
                self.assertIn("cancelled_runs", data)
                self.assertIn("Stop darurat", data["message"])

                with urllib.request.urlopen(url.rstrip("/") + "/xiaodesk.ico", timeout=5.0) as resp:
                    ico_bytes = resp.read()
                self.assertEqual(resp.status, 200)
                self.assertGreater(len(ico_bytes), 100)

                # Category extension filters work accurately
                code, _, docx_doc = self._req(url, tok, "POST", "/api/docs/create", {"skill": "/docx", "title": "Uji Chip Word", "content": "Isi"})
                self.assertEqual(code, 200)
                code, _, filtered = self._req(url, tok, "GET", "/api/files?category=DOCX")
                self.assertEqual(code, 200)
                self.assertTrue(any(f["file_id"] == docx_doc["file"]["file_id"] for f in filtered["files"]))
                self._req(url, tok, "POST", "/api/files/delete", {"file_id": docx_doc["file"]["file_id"], "confirm": True})

                # 11. Settings + DPAPI BYOK + delete-mcp bugfix check (must NOT raise TypeError!)
                code, _, data = self._req(url, tok, "GET", "/api/settings")
                self.assertEqual(code, 200)
                self.assertEqual(len(data["all_namespaces"]), 11)

                code, _, data = self._req(url, tok, "POST", "/api/settings", {
                    "llm_api_key": "sk-byok-demo-9999",
                    "llm_model": "gpt-4o-mini",
                    "minimize_to_tray": True,
                })
                self.assertEqual(code, 200)
                code, _, data = self._req(url, tok, "GET", "/api/settings")
                self.assertTrue(data["llm_api_key_set"])
                self.assertNotIn("demo-9999", data["llm_api_key_preview"])

                code, _, data = self._req(url, tok, "POST", "/api/settings/delete-mcp", {"confirm": False})
                self.assertEqual(code, 400)
                self.assertEqual(data["status"], "confirmation_required")
                with patch.dict(os.environ, {}, clear=False):
                    code, _, data = self._req(url, tok, "POST", "/api/settings/delete-mcp", {"confirm": True})
                self.assertEqual(code, 200)
                self.assertFalse(state.get_mcp_endpoint_masked()[0])
            finally:
                httpd.shutdown()
                httpd.server_close()
                state.shutdown()


if __name__ == "__main__":
    unittest.main()
