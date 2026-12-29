"""Tests for the 4-phase automation orchestrator (persistent resume) and smart Ego Lite hands/login tools."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
import unittest
from pathlib import Path

from src.desktop_app.database import XiaoDeskDatabase
from src.desktop_app.workflow_engine import WorkflowRunner
from src.mcp.mcp_server import McpServer
from src.mcp.tools.ego.service import EgoBrowserService
from src.utils.google_accounts import (
    delete_account,
    find_site_account,
    load_site_accounts,
    record_site_account,
    upsert_account,
)


class _SimpleFakeWa:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def send_output(self, *, caption="", file_path="", file_id="", req_id="", run_id=""):
        self.sent.append({"caption": caption, "file_path": file_path, "file_id": file_id})
        return {"status": "success", "wa_id": "wa_test0001", "phone": "628123"}


class TestOrchestratorPersistenceAcrossDisconnect(unittest.TestCase):
    def test_plan_confirm_resume_and_wa_gate_across_reconnects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hub = root / "Hub"
            out_dir = hub / "Output"
            data_dir = hub / "Data"
            out_dir.mkdir(parents=True)
            data_dir.mkdir(parents=True)
            src = out_dir / "catatan.txt"
            src.write_text("Data penjualan Q4 naik 20 persen.", encoding="utf-8")

            def make_server(db: XiaoDeskDatabase, wa) -> tuple[McpServer, WorkflowRunner]:
                runner = WorkflowRunner(db=db, output_dir=out_dir, ego_service=None, wa_client=wa)
                srv = McpServer(
                    {"home_dir": str(hub), "enabled_namespaces": ["automation"]},
                    automation_runtime_provider=lambda: (db, runner, wa),
                )
                srv.register_tools()
                return srv, runner

            db1 = XiaoDeskDatabase(data_dir / "xiaodesk.db")
            try:
                wa = _SimpleFakeWa()
                wf = db1.save_workflow(
                    name="Uji Putus",
                    nodes=[
                        {"nd_id": "nd_1", "node_type": "folder", "label": "Baca", "config": {"path": str(src)}, "prompt": "Baca catatan"},
                        {"nd_id": "nd_2", "node_type": "prompt", "label": "Ringkas", "prompt": "Ringkas isi menjadi 3 poin"},
                        {"nd_id": "nd_3", "node_type": "wa", "label": "Kirim", "prompt": "Kirim laporan ke WhatsApp"},
                    ],
                    edges=[
                        {"source_nd_id": "nd_1", "target_nd_id": "nd_2"},
                        {"source_nd_id": "nd_2", "target_nd_id": "nd_3"},
                    ],
                )

                async def call(srv: McpServer, i: int, name: str, arguments: dict) -> dict:
                    r = await srv.handle_message(
                        {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
                    )
                    return json.loads(r["result"]["content"][0]["text"])

                # Session 1: start run → pauses needs_ai_plan on node 2 (prompt node without BYOK)
                srv1, _ = make_server(db1, wa)
                run_res = asyncio.run(call(srv1, 1, "automation.run", {"target": "uji putus"}))
                self.assertEqual(run_res["status"], "paused")
                self.assertEqual(run_res["phase"], "needs_ai_plan")
                rid = run_res["run_id"]
                self.assertEqual(run_res["pending_nd_id"], "nd_2")
                # confirm before plan is rejected
                rej = asyncio.run(call(srv1, 2, "automation.confirm_node", {"run_id": rid, "nd_id": "nd_2", "extracted_data": "x"}))
                self.assertEqual(rej["status"], "error")
                self.assertIn("plan_node", rej["message"])

                # --- Simulate MCP session disconnect: fresh DB connection + fresh server ---
                srv2, _ = make_server(db1, wa)
                resumed = asyncio.run(call(srv2, 3, "automation.resume", {}))
                self.assertTrue(resumed["found"])
                self.assertEqual(resumed["run_id"], rid)
                self.assertEqual(resumed["status"], "success")
                self.assertEqual(resumed["phase"], "needs_ai_plan")
                self.assertEqual(resumed["current_nd_id"], "nd_2")
                self.assertIn("plan_node", " ".join(resumed["next_actions_for_ai"]))

                plan_res = asyncio.run(
                    call(
                        srv2,
                        4,
                        "automation.plan_node",
                        {
                            "run_id": rid,
                            "nd_id": "nd_2",
                            "goal": "Meringkas isi catatan menjadi 3 poin",
                            "checklist": "baca hasil node 1; tulis 3 poin ringkasan",
                            "done_when": "3 poin ringkasan sesuai isi catatan",
                        },
                    )
                )
                self.assertEqual(plan_res["status"], "success")
                self.assertEqual(plan_res["phase"], "needs_ai_action")
                self.assertEqual(len(plan_res["plan"]["checklist"]), 2)

                # --- Second disconnect: resume from persisted DB state after plan ---
                srv3, _ = make_server(db1, wa)
                resumed2 = asyncio.run(call(srv3, 5, "automation.resume", {"run_id": rid}))
                self.assertEqual(resumed2["phase"], "needs_ai_action")
                self.assertEqual(resumed2["plan"]["goal"], "Meringkas isi catatan menjadi 3 poin")

                # Lazy output (prompt echo) rejected by verify gate
                lazy = asyncio.run(
                    call(srv3, 6, "automation.confirm_node", {"run_id": rid, "nd_id": "nd_2", "verified": True, "extracted_data": "Ringkas isi menjadi 3 poin"})
                )
                self.assertEqual(lazy["status"], "error")
                self.assertIn("ditolak", lazy["message"])

                # verified=true → node 2 success, engine AUTO-CONTINUES to node 3 WA (auto-deferred!)
                cont = asyncio.run(
                    call(
                        srv3,
                        7,
                        "automation.confirm_node",
                        {
                            "run_id": rid,
                            "nd_id": "nd_2",
                            "verified": True,
                            "extracted_data": "1. Penjualan Q4 naik 20 persen.\n2. Tren positif.\n3. Perlu pertahankan strategi.",
                            "note": "3 poin sudah sesuai isi catatan.",
                        },
                    )
                )
                self.assertEqual(cont["status"], "paused")
                self.assertEqual(cont["phase"], "waiting_wa_report")
                self.assertEqual(cont["pending_wa_nd_id"], "nd_3")
                self.assertEqual(len(wa.sent), 0)

                # --- Third disconnect: resume → waiting_wa_report; send_wa prompt echo blocked, real report succeeds ---
                srv4, _ = make_server(db1, wa)
                resumed3 = asyncio.run(call(srv4, 8, "automation.resume", {"target": "uji putus"}))
                self.assertEqual(resumed3["phase"], "waiting_wa_report")
                blocked = asyncio.run(
                    call(srv4, 9, "automation.send_wa", {"run_id": rid, "message": "Kirim laporan ke WhatsApp"})
                )
                self.assertEqual(blocked["status"], "blocked")
                sent = asyncio.run(
                    call(
                        srv4,
                        10,
                        "automation.send_wa",
                        {
                            "run_id": rid,
                            "title": "Ringkasan Q4",
                            "message": "• Penjualan Q4 naik 20 persen\n• Tren positif\n• Pertahankan strategi",
                        },
                    )
                )
                self.assertEqual(sent["status"], "success")
                self.assertTrue(sent["run_updated"])
                final_run = db1.get_run(rid)
                self.assertEqual(final_run["status"], "success")
                self.assertEqual(final_run["phase"], "")
                self.assertEqual(final_run["completed_nodes"], 3)
                self.assertEqual(len(wa.sent), 1)
                self.assertEqual(len(db1.list_runs()), 1)  # upgraded same run_id, no duplicates
            finally:
                db1.close()

    def test_verified_false_keeps_node_paused_and_ungreen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "Output"
            out_dir.mkdir()
            db = XiaoDeskDatabase(root / "wf.db")
            try:
                wa = _SimpleFakeWa()
                runner = WorkflowRunner(db=db, output_dir=out_dir, ego_service=None, wa_client=wa)
                wf = db.save_workflow(
                    name="Uji Gagal Verifikasi",
                    nodes=[
                        {"nd_id": "nd_a", "node_type": "prompt", "label": "Analisis", "prompt": "Analisis data penjualan"},
                        {"nd_id": "nd_b", "node_type": "wa", "label": "Kirim", "prompt": "Kirim hasil analisis"},
                    ],
                    edges=[{"source_nd_id": "nd_a", "target_nd_id": "nd_b"}],
                )
                r0 = runner.run_workflow_sync(wf["wf_id"], req_id="req_v1")
                self.assertEqual(r0["phase"], "needs_ai_plan")
                rid = r0["run_id"]
                runner.submit_node_plan(rid, "nd_a", goal="Analisis data", checklist="baca data", done_when="analisis selesai")
                r_bad = runner.verify_and_continue_node(rid, "nd_a", verified=False, note="Data belum lengkap, ulangi baca.")
                self.assertEqual(r_bad["status"], "paused")
                self.assertFalse(r_bad["confirmed"])
                self.assertEqual(r_bad["phase"], "needs_ai_action")
                self.assertIn("from_node", r_bad["retry_hint"])
                run_now = db.get_run(rid)
                step_a = next(s for s in run_now["steps"] if s["nd_id"] == "nd_a")
                self.assertEqual(step_a["status"], "paused")
                self.assertEqual(step_a["proof"].get("confirmed"), None)
                self.assertEqual(run_now["status"], "paused")
                # WA must never fire while upstream isn't verified
                self.assertEqual(len(wa.sent), 0)
            finally:
                db.close()


class _QueueEgo(EgoBrowserService):
    """EgoBrowserService stub: routes _run_mjs scripts to configurable handlers/queues."""

    def __init__(self, output_dir: Path) -> None:
        super().__init__(output_dir=output_dir)
        self.scripts: list[str] = []
        self.envs: list[dict[str, str]] = []
        self.secrets: list[str] = []
        self.queue: list[dict] = []
        self.open_space = "xiaodesk-acc-kuliah"

    async def _run_mjs(
        self,
        script_body: str,
        *,
        timeout: int = 45,
        extra_env: dict[str, str] | None = None,
        secret_value: str = "",
    ) -> dict:
        import re

        self.scripts.append(script_body)
        self.envs.append(dict(extra_env or {}))
        self.secrets.append(secret_value)
        if "const spName = " in script_body and "const reqProfileId = " in script_body:
            sp = re.search(r"const spName = (\"[^\"]*\")", script_body)
            sp_name = json.loads(sp.group(1)) if sp else self.open_space
            pid = re.search(r"const reqProfileId = (\"[^\"]*\")", script_body)
            pid_val = json.loads(pid.group(1)) if pid else ""
            return {
                "status": "success",
                "space": sp_name,
                "space_id": 2,
                "profile_id": pid_val,
                "page_label": "p1",
                "url": "https://simba.ftupb.com/workspace/skripsi",
                "title": "SIMBA",
                "reused_existing": False,
                "snapshot": "Ringkasan halaman SIMBA",
            }
        if "let stage = 'not_found'" in script_body:
            return self.queue.pop(0) if self.queue else {"status": "success", "stage": "not_found", "clicked": False}
        if "clickedAccount" in script_body:
            return self.queue.pop(0) if self.queue else {"status": "success", "clicked_account": False}
        return self.queue.pop(0) if self.queue else {"status": "success"}


class TestSmartHandsAndLogin(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.out = self.root / "Output"
        self.out.mkdir()
        self.svc = _QueueEgo(self.out)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_read_text_pagination_and_extract_filters(self) -> None:
        self.svc.queue.append({"status": "success", "space": "s", "page_label": "p1", "url": "https://x.test", "title": "T", "text": "A" * 300})
        r = asyncio.run(self.svc.read_text(space="s", page_label="p1", limit=200, offset=50))
        self.assertEqual(len(r["text"]), 200)
        self.assertEqual(r["text_total_chars"], 300)
        self.assertTrue(r["truncated"])
        self.assertEqual(r["next_offset"], 250)

        payload = {
            "status": "success",
            "space": "s",
            "page_label": "p1",
            "url": "https://edlink.test",
            "title": "Edlink",
            "headings": ["Perlu Dikerjakan", "Kelas"],
            "links": [
                {"text": "Tugas Smart Home", "href": "https://edlink.test/t/1"},
                {"text": "Profil", "href": "https://edlink.test/profile"},
            ],
            "tables": [
                {"rows": [["Mata Kuliah", "Tugas"], ["Cyber Physical", "Soal Smart Home"]]},
                {"rows": [["Nilai", "A"]]},
            ],
            "list_items": ["Tugas A", "Tugas B", "Info lain"],
            "inputs": [{"tag": "input", "type": "text", "name": "q", "placeholder": "Cari", "aria": "", "value": ""}],
        }
        self.svc.queue.append(dict(payload))
        links = asyncio.run(self.svc.extract(space="s", page_label="p1", what="links", query="tugas"))
        self.assertEqual(links["count"], 1)
        self.assertEqual(links["items"][0]["text"], "Tugas Smart Home")
        self.svc.queue.append(dict(payload))
        tables = asyncio.run(self.svc.extract(space="s", page_label="p1", what="tables", query="smart"))
        self.assertEqual(tables["count"], 1)
        self.assertEqual(tables["items"][0]["rows"][0][0], "Cyber Physical")
        self.svc.queue.append(dict(payload))
        lst = asyncio.run(self.svc.extract(space="s", page_label="p1", what="list", query="Tugas"))
        self.assertEqual(len(lst["items"]), 2)

    def test_wait_click_dialog_upload_download_tabs_state(self) -> None:
        self.svc.queue.append({"status": "success", "space": "s", "page_label": "p1", "matched": True, "text_matched": True, "timed_out": False, "url": "https://x", "title": "X"})
        w = asyncio.run(self.svc.wait_for(space="s", page_label="p1", text="berhasil", timeout_ms=1000))
        self.assertTrue(w["matched"])
        self.assertTrue("waitForURL" in self.svc.scripts[-1] or "waitForSelector" in self.svc.scripts[-1] or "waitOpts" in self.svc.scripts[-1])

        self.svc.queue.append({"status": "success", "clicked": True, "element": {"tag": "a", "text": "Tugas"}, "space": "s", "page_label": "p1", "url": "https://x", "title": "X", "snapshot": "fresh snapshot"})
        c = asyncio.run(self.svc.click(space="s", page_label="p1", text="Tugas", role="link", timeout_ms=1000))
        self.assertTrue(c["clicked"])
        self.assertEqual(c["element"]["text"], "Tugas")
        self.assertIn("scrollIntoView", self.svc.scripts[-1])

        self.svc.queue.append({"status": "success", "handled": True, "action": "accept", "space": "s", "page_label": "p1"})
        d = asyncio.run(self.svc.dialog(action="accept", prompt_text="ok", space="s", page_label="p1"))
        self.assertTrue(d["handled"])
        self.assertIn("acceptDialog", self.svc.scripts[-1])
        self.svc.queue.append({"status": "success", "handled": True, "action": "dismiss", "space": "s", "page_label": "p1"})
        d2 = asyncio.run(self.svc.dialog(action="dismiss", space="s", page_label="p1"))
        self.assertIn("dismissDialog", self.svc.scripts[-1])

        up_file = self.out / "tugas.pdf"
        up_file.write_bytes(b"%PDF-1.4 fake")
        self.svc.queue.append({"status": "success", "uploaded": True, "path": str(up_file), "space": "s", "page_label": "p1", "url": "https://gemini.test", "title": "Gemini"})
        u = asyncio.run(self.svc.upload_file(space="s", page_label="p1", target="input[type=file]", path="tugas.pdf"))
        self.assertTrue(u["uploaded"])
        self.assertIn("setInputFiles", self.svc.scripts[-1])
        with self.assertRaises(ValueError):
            asyncio.run(self.svc.upload_file(path="tidak_ada.pdf"))

        self.svc.queue.append({"status": "success", "downloaded": True, "path": str(self.out / "Downloads" / "a.pdf"), "filename": "a.pdf", "space": "s", "page_label": "p1", "page_url": "https://x", "title": "X"})
        dl = asyncio.run(self.svc.download(space="s", page_label="p1", target="a.download", timeout_ms=1000))
        self.assertTrue(dl["downloaded"])
        self.assertIn("waitForEvent('download'", self.svc.scripts[-1])

        self.svc.queue.append({"status": "success", "action": "list", "space": "s", "tabs": [{"label": "p1"}], "url": "https://x", "title": "X"})
        tabs = asyncio.run(self.svc.tabs(action="list", space="s"))
        self.assertEqual(tabs["action"], "list")
        self.svc.queue.append({"status": "success", "action": "new", "space": "s", "page_label": "p2", "url": "https://y", "title": "Y"})
        nt = asyncio.run(self.svc.tabs(action="new", space="s", url="https://y"))
        self.assertEqual(nt["page_label"], "p2")

        self.svc.queue.append({"status": "success", "space": "s", "exists": True, "page_label": "p1", "url": "https://x", "title": "X", "tabs": [], "page_labels": ["p1"]})
        st = asyncio.run(self.svc.state(space="s", page_label="p1"))
        self.assertTrue(st["exists"])
        self.assertEqual(st["url"], "https://x")

    def test_session_check_login_and_captcha_classification(self) -> None:
        def eval_resp(url: str, text: str, has_pw=False, google_btn=False, email=""):
            return {
                "status": "success",
                "space": "s",
                "page_label": "p1",
                "title": "Login",
                "url": url,
                "text": text,
                "hasPassword": has_pw,
                "googleBtn": google_btn,
                "email": email,
            }

        self.svc.queue.append(eval_resp("https://app.test/login", "Masuk dengan Google"))
        r1 = asyncio.run(self.svc.session_check(space="s", page_label="p1"))
        self.assertFalse(r1["logged_in"])
        self.assertEqual(r1["state"], "needs_login")
        self.assertTrue(r1["has_password_input"] is False)

        self.svc.queue.append(eval_resp("https://app.test/verify", "Verifikasi bahwa anda manusia"))
        r2 = asyncio.run(self.svc.session_check(space="s", page_label="p1"))
        self.assertEqual(r2["state"], "captcha_blocked")

        self.svc.queue.append(eval_resp("https://app.test/home", "Selamat datang, Profil Saya • Tugas", email="user@gmail.com"))
        r3 = asyncio.run(self.svc.session_check(space="s", page_label="p1"))
        self.assertTrue(r3["logged_in"])
        self.assertEqual(r3["state"], "logged_in")
        self.assertEqual(r3["detected_email"], "user@gmail.com")

    def test_google_login_flow_and_learned_mapping(self) -> None:
        upsert_account(self.out, label="Kuliah", email="kuliah@gmail.com", ego_profile_id="Profile 7")
        # Order of _run_mjs calls: open_url → session_check(initial) → click google → account chooser → session_check(final)
        self.svc.queue.append({
            "status": "success", "space": "s", "page_label": "p1", "title": "Login", "url": "https://simba.ftupb.com/login",
            "text": "Masuk dengan Google", "hasPassword": False, "googleBtn": True, "email": "",
        })
        self.svc.queue.append({
            "status": "success", "stage": "google_accounts", "clicked": {"text": "masuk dengan google", "tag": "a"},
            "url": "https://accounts.google.com/identifier", "title": "Pilih akun", "has_password": False,
            "text": "pilih akun", "emails": ["kuliah@gmail.com", "lain@gmail.com"], "space": "s", "page_label": "p1",
        })
        self.svc.queue.append({
            "status": "success", "clicked_account": True, "url": "https://simba.ftupb.com/workspace/skripsi",
            "title": "SIMBA", "has_password": False, "text": "workspace skripsi siap", "space": "s", "page_label": "p1",
        })
        self.svc.queue.append({
            "status": "success", "space": "s", "page_label": "p1", "title": "SIMBA", "url": "https://simba.ftupb.com/workspace/skripsi",
            "text": "Dashboard skripsi", "hasPassword": False, "googleBtn": False, "email": "kuliah@gmail.com",
        })
        res = asyncio.run(self.svc.google_login(url="https://simba.ftupb.com/login", account="Kuliah"))
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["logged_in"])
        self.assertEqual(res["account"]["email"], "kuliah@gmail.com")
        # mapping learned from successful google login
        mapped = find_site_account(self.out, "https://simba.ftupb.com/workspace/skripsi")
        self.assertIsNotNone(mapped)
        self.assertEqual(mapped["email"], "kuliah@gmail.com")

    def test_google_login_password_wall_requires_user(self) -> None:
        upsert_account(self.out, label="Kuliah", email="kuliah@gmail.com", ego_profile_id="Profile 7")
        self.svc.queue.append({
            "status": "success", "space": "s", "page_label": "p1", "title": "Login", "url": "https://simba.ftupb.com/login",
            "text": "Masuk dengan Google", "hasPassword": False, "googleBtn": True, "email": "",
        })
        self.svc.queue.append({
            "status": "success", "stage": "google_accounts", "clicked": {"text": "masuk dengan google", "tag": "a"},
            "url": "https://accounts.google.com/signin", "title": "Login Google", "has_password": True,
            "text": "masukkan kata sandi", "emails": [], "space": "s", "page_label": "p1",
        })
        res = asyncio.run(self.svc.google_login(url="https://simba.ftupb.com/login", account="Kuliah"))
        self.assertFalse(res["logged_in"])
        self.assertEqual(res["state"], "needs_user_login")
        self.assertTrue(res["needs_user_login"])

    def test_domain_mapping_functions_and_auto_apply_in_open(self) -> None:
        upsert_account(self.out, label="Kuliah", email="kuliah@gmail.com", ego_profile_id="Profile 7")
        record_site_account(self.out, "https://simba.ftupb.com/workspace", "kuliah@gmail.com", source="explicit_account")
        self.assertEqual(find_site_account(self.out, "https://www.simba.ftupb.com/x")["email"], "kuliah@gmail.com")
        self.assertEqual(find_site_account(self.out, "sub.simba.ftupb.com")["email"], "kuliah@gmail.com")
        self.assertIsNone(find_site_account(self.out, "https://other.test"))
        acc_res = asyncio.run(self.svc.account_for("simba.ftupb.com"))
        self.assertTrue(acc_res["found"])
        self.assertEqual(acc_res["email"], "kuliah@gmail.com")
        self.assertEqual(acc_res["space_name"], "xiaodesk-acc-kuliah")

        # open_url with no account param now auto-applies the learned domain→account mapping
        res = asyncio.run(self.svc.open_url("https://simba.ftupb.com/workspace/skripsi", bring_to_front=False, reuse_existing=False))
        self.assertEqual(res["status"], "success")
        joined = "\n".join(self.svc.scripts)
        self.assertIn('const spName = "xiaodesk-acc-kuliah"', joined)
        self.assertIn('const reqProfileId = "Profile 7"', joined)
        self.assertEqual(res["account_source"], "learned_domain")
        self.assertEqual(res["account"]["email"], "kuliah@gmail.com")

        # deleting account cleans its learned mappings
        acc_id = upsert_account(self.out, label="Kuliah", email="kuliah@gmail.com", ego_profile_id="Profile 7")["acc_id"]
        self.assertTrue(delete_account(self.out, acc_id))
        self.assertNotIn("simba.ftupb.com", load_site_accounts(self.out))

    def test_session_check_detects_guest_login_button(self) -> None:
        self.svc.queue.append({
            "status": "success",
            "space": "40",
            "page_label": "p1",
            "title": "Google Gemini",
            "url": "https://gemini.google.com/app?hl=id&pli=1",
            "text": "Selamat liburan! Login Persyaratan Google",
            "hasPassword": False,
            "googleBtn": False,
            "bareLoginBtn": True,
            "email": "",
        })
        r = asyncio.run(self.svc.session_check(space="40", page_label="p1"))
        self.assertFalse(r["logged_in"])
        self.assertEqual(r["state"], "needs_login")
        self.assertTrue(r["has_login_button"])

    def test_confirm_node_advances_into_async_url_node_inside_event_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hub = root / "Hub"
            out_dir = hub / "Output"
            data_dir = hub / "Data"
            out_dir.mkdir(parents=True)
            data_dir.mkdir(parents=True)
            db = XiaoDeskDatabase(data_dir / "xiaodesk.db")
            try:
                wa = _SimpleFakeWa()

                class _AsyncUrlEgo:
                    async def open_url(self, u: str, **kw):
                        await asyncio.sleep(0.01)
                        return {
                            "status": "success",
                            "url": u,
                            "title": "Google Gemini",
                            "space": kw.get("space") or "40",
                            "reused_existing": False,
                            "snapshot": '[p1 "Google Gemini"]\nSelamat liburan!',
                        }

                runner = WorkflowRunner(db=db, output_dir=out_dir, ego_service=_AsyncUrlEgo(), wa_client=wa)
                srv = McpServer(
                    {"home_dir": str(hub), "enabled_namespaces": ["automation"]},
                    automation_runtime_provider=lambda: (db, runner, wa),
                )
                srv.register_tools()
                wf = db.save_workflow(
                    name="URL -> URL",
                    nodes=[
                        {"nd_id": "u1", "node_type": "url", "label": "1. Edlink", "config": {"url": "https://edlink.id/classes", "space": "48"}, "prompt": "Cari tugas"},
                        {"nd_id": "u2", "node_type": "url", "label": "2. Gemini", "config": {"url": "https://gemini.google.com/app", "space": "40"}, "prompt": "Upload tugas dan cek respon"},
                    ],
                    edges=[{"source_nd_id": "u1", "target_nd_id": "u2"}],
                )

                async def _drive() -> dict:
                    async def call(i: int, name: str, arguments: dict) -> dict:
                        r = await srv.handle_message(
                            {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
                        )
                        return json.loads(r["result"]["content"][0]["text"])

                    r1 = await call(1, "automation.run", {"target": wf["wf_id"]})
                    self.assertEqual(r1["phase"], "needs_ai_plan")
                    rid = r1["run_id"]
                    await call(2, "automation.plan_node", {"run_id": rid, "nd_id": "u1", "goal": "Cek tugas", "checklist": "buka edlink", "done_when": "ada tugas"})
                    # Must NOT raise asyncio.run() cannot be called from a running event loop!
                    return await call(3, "automation.confirm_node", {"run_id": rid, "nd_id": "u1", "verified": True, "extracted_data": "Ditemukan 4 tugas Edlink."})

                c1 = asyncio.run(_drive())
                self.assertEqual(c1["status"], "paused")
                self.assertTrue(c1.get("confirmed"))
                self.assertEqual(c1.get("pending_nd_id"), "u2")
                self.assertEqual(c1.get("phase"), "needs_ai_plan")
                self.assertEqual(c1["upstream_data"][0]["output_text"], "Ditemukan 4 tugas Edlink.")
            finally:
                db.close()

    def test_session_resume_confirmation_and_jump_node(self) -> None:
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
            src = out_dir / "tugas_edlink.txt"
            src.write_text("Soal Smart Home Slide 71 & UAS CPS.", encoding="utf-8")
            db = XiaoDeskDatabase(data_dir / "xiaodesk.db")
            try:
                wa = _SimpleFakeWa()

                class _FakeUrl:
                    async def open_url(self, u: str, **kw):
                        return {"status": "success", "url": u, "title": "Gemini", "space": "40", "reused_existing": False, "snapshot": '[p1 "Gemini"]\nMinta Gemini'}

                runner = WorkflowRunner(db=db, output_dir=out_dir, ego_service=_FakeUrl(), wa_client=wa)
                srv = McpServer(
                    {"home_dir": str(hub), "enabled_namespaces": ["automation", "memory"]},
                    automation_runtime_provider=lambda: (db, runner, wa),
                )
                srv.register_tools()
                wf = db.save_workflow(
                    name="Alur Lompat",
                    nodes=[
                        {"nd_id": "j1", "node_type": "folder", "label": "1. Baca Tugas", "config": {"path": str(src)}, "prompt": "Baca daftar tugas"},
                        {"nd_id": "j2", "node_type": "url", "label": "2. Gemini", "config": {"url": "https://gemini.google.com/app", "space": "40"}, "prompt": "Upload ke Gemini"},
                        {"nd_id": "j3", "node_type": "skill", "label": "3. Buat PDF", "skill": "/pdf", "config": {"title": "Ringkasan Tugas"}, "prompt": "Buat PDF rapi"},
                        {"nd_id": "j4", "node_type": "wa", "label": "4. WhatsApp", "prompt": "Kirim ke WA"},
                    ],
                    edges=[
                        {"source_nd_id": "j1", "target_nd_id": "j2"},
                        {"source_nd_id": "j2", "target_nd_id": "j3"},
                        {"source_nd_id": "j3", "target_nd_id": "j4"},
                    ],
                )

                async def _run_scenario() -> None:
                    async def call(i: int, name: str, arguments: dict) -> dict:
                        r = await srv.handle_message(
                            {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
                        )
                        return json.loads(r["result"]["content"][0]["text"])

                    r1 = await call(1, "automation.run", {"target": wf["wf_id"]})
                    self.assertEqual(r1["phase"], "needs_ai_plan")
                    rid = r1["run_id"]
                    self.assertEqual(r1["pending_nd_id"], "j2")

                    # Check memory.get_recent & automation.resume confirmation prompt
                    mem = MemoryVaultService(vault_dir=vault_dir, log_dir=hub / "Log", output_dir=out_dir)
                    brief = await mem.get_recent(days=3)
                    self.assertIn("Apakah kamu yakin ingin melanjutkan sesi terakhir", brief["suggested_followup"])

                    res = await call(2, "automation.resume", {"run_id": rid})
                    self.assertIn("Apakah kamu yakin", res["confirm_prompt_for_user"])
                    self.assertEqual(len(res["completed_work_summary"]), 1)
                    self.assertEqual(len(res["jump_options"]), 4)

                    # Jump WITHOUT user confirmation -> blocked cleanly
                    g_req = await call(3, "automation.jump_node", {"run_id": rid, "to_node": "3"})
                    self.assertEqual(g_req["status"], "confirmation_required")
                    self.assertIn("Apakah kamu yakin", g_req["ask_user"])

                    # Jump WITH user confirmation directly to Node 3 (/pdf) -> skips j2, preserves j1!
                    j_res = await call(4, "automation.jump_node", {"run_id": rid, "to_node": "3", "confirmed_by_user": True, "note": "User minta langsung ke PDF"})
                    self.assertEqual(j_res["status"], "paused")
                    self.assertEqual(j_res["pending_nd_id"], "j3")
                    self.assertEqual(j_res["jumped_to"]["nd_id"], "j3")

                    await call(5, "automation.plan_node", {"run_id": rid, "nd_id": "j3", "goal": "Buat PDF tugas", "checklist": "format rapi", "done_when": "PDF siap"})
                    c3 = await call(6, "automation.confirm_node", {"run_id": rid, "nd_id": "j3", "verified": True, "extracted_data": "# Tugas CPS\n- Soal Smart Home Slide 71"})
                    self.assertEqual(c3["phase"], "waiting_wa_report")
                    fid = c3["node_output"]["file_id"]
                    sw = await call(7, "automation.send_wa", {"run_id": rid, "title": "Tugas CPS", "message": "• Soal Smart Home Slide 71 siap.", "file_id": fid})
                    self.assertEqual(sw["status"], "success")
                    self.assertEqual(len(wa.sent), 1)
                    self.assertTrue(wa.sent[0]["file_path"].endswith(".pdf"))

                asyncio.run(_run_scenario())
            finally:
                db.close()

    def test_self_heal_js_dialog_and_transient_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "Output"
            out_dir.mkdir()
            db = XiaoDeskDatabase(root / "sh.db")
            try:
                wa = _SimpleFakeWa()
                dlg_calls: list[dict] = []
                open_tries = {"n": 0}

                class _DialogEgo:
                    async def dialog(self, **kw):
                        dlg_calls.append(kw)
                        return {"status": "success", "handled": True}

                    async def open_url(self, u: str, **kw):
                        open_tries["n"] += 1
                        if open_tries["n"] == 1:
                            return {"status": "error", "message": "blocked by an open JavaScript dialog; call page.dismissDialog()"}
                        return {"status": "success", "url": u, "title": "Edlink", "space": kw.get("space") or "48", "reused_existing": True, "snapshot": '[p1 "Edlink"]\nBeranda Edlink'}

                runner = WorkflowRunner(db=db, output_dir=out_dir, ego_service=_DialogEgo(), wa_client=wa)
                wf = db.save_workflow(
                    name="Self Heal URL",
                    nodes=[{"nd_id": "sh1", "node_type": "url", "label": "Portal", "config": {"url": "https://edlink.id/classes", "space": "48"}, "prompt": "Halaman utama"}],
                    edges=[],
                )
                r = runner.run_workflow_sync(wf["wf_id"])
                self.assertEqual(r["status"], "success")
                self.assertEqual(len(dlg_calls), 1)
                self.assertEqual(dlg_calls[0]["space"], "48")
                strats = [a["strategy"] for a in r["attempts_summary"][0]["attempts"]]
                self.assertIn("self_heal_dismiss_dialog", strats)
            finally:
                db.close()

    def test_dev_read_document_formats(self) -> None:
        from src.desktop_app.doc_skills import generate_document
        from src.mcp.tools.dev.service import DevWorkspaceService

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "Output"
            out_dir.mkdir()
            svc = DevWorkspaceService(workspace=out_dir)

            pdf_p = generate_document("/pdf", title="Materi Smart Home", content="# Bab 1 Pendahuluan\nPengenalan IoT.\n# Bab 2 Pembahasan\nSoal Smart Building di Slide 71.", output_dir=out_dir)
            pptx_p = generate_document("/pptx", title="Kuliah CPS", content="# Slide Intro\nIoT dasar\n# Smart Building\nSensor suhu dan aktuator.", output_dir=out_dir)
            docx_p = generate_document("/docx", title="Catatan Dosen", content="# Instruksi UAS\nKerjakan 9 tahapan CPS.", output_dir=out_dir)
            xlsx_p = generate_document("/xlsx", title="Nilai Kelas", content="Nama,Nilai\nAndi,90\nBudi,85", output_dir=out_dir)

            async def _check() -> None:
                o_pdf = await svc.read_document(str(pdf_p), mode="outline")
                self.assertEqual(o_pdf["status"], "success")
                self.assertGreaterEqual(o_pdf["total_units"], 1)
                s_pdf = await svc.read_document(str(pdf_p), mode="search", query="Slide 71")
                self.assertEqual(s_pdf["match_count"], 1)

                o_ppt = await svc.read_document(str(pptx_p), mode="outline")
                self.assertEqual(o_ppt["format"], "pptx")
                self.assertEqual(o_ppt["total_units"], 3)
                c_ppt = await svc.read_document(str(pptx_p), mode="content", unit_start=2, unit_end=3)
                self.assertIn("Sensor suhu", c_ppt["content"])

                c_doc = await svc.read_document(str(docx_p), mode="content", unit_start=1, unit_end=2)
                self.assertIn("9 tahapan CPS", c_doc["content"])

                s_xls = await svc.read_document(str(xlsx_p), mode="search", query="Andi")
                self.assertEqual(s_xls["match_count"], 1)

            asyncio.run(_check())

    def test_office_cli_integration_and_python_fallback(self) -> None:
        from unittest.mock import patch
        from src.desktop_app.doc_skills import generate_document
        from src.desktop_app.office_cli import find_officecli_binary
        from src.mcp.tools.dev.service import DevWorkspaceService

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "Output"
            out_dir.mkdir()
            svc = DevWorkspaceService(workspace=out_dir)

            # 1. Fallback when officecli is missing must still produce valid files via Python engines
            with patch("src.desktop_app.office_cli.find_officecli_binary", return_value=None):
                fb_doc = generate_document("/docx", title="Fallback Doc", content="# Bab 1\nTeks biasa.", output_dir=out_dir)
                fb_xls = generate_document("/xlsx", title="Fallback Xls", content="Item,Skor\nA,10", output_dir=out_dir)
                fb_ppt = generate_document("/pptx", title="Fallback Ppt", content="# Slide 1\nIsi slide", output_dir=out_dir)
                self.assertTrue(fb_doc.is_file() and fb_doc.stat().st_size > 0)
                self.assertTrue(fb_xls.is_file() and fb_xls.stat().st_size > 0)
                self.assertTrue(fb_ppt.is_file() and fb_ppt.stat().st_size > 0)

            exe = find_officecli_binary()
            if not exe:
                self.skipTest("officecli binary not installed on this machine")

            async def _check_live_officecli() -> None:
                st = await svc.office_cli("status")
                self.assertEqual(st["status"], "success")
                self.assertTrue(st["installed"])

                # 2. generate_document uses OfficeCLI and closes resident lock so read_document works immediately
                doc_p = generate_document(
                    "/docx",
                    title="Laporan OfficeCLI",
                    content="# Ringkasan\nLaporan **resmi**.\n\n| Mata Kuliah | Batas |\n|---|---|\n| CPS | 30 Des |",
                    output_dir=out_dir,
                    prompt_note="Rapikan tabel tugas",
                )
                xls_p = generate_document(
                    "/xlsx",
                    title="Rekap Nilai",
                    content="| Siswa | Nilai |\n|---|---|\n| Andi | 90 |\n| Budi | 80 |\n| Rata-rata | =AVERAGE(B2:B3) |",
                    output_dir=out_dir,
                )
                ppt_p = generate_document(
                    "/pptx",
                    title="Presentasi CPS",
                    content="# Konsep Smart Home\nSensor suhu\nAktuator relay",
                    output_dir=out_dir,
                )

                val_doc = await svc.office_cli("validate", path=str(doc_p))
                self.assertEqual(val_doc["status"], "success", msg=val_doc)
                val_ppt = await svc.office_cli("validate", path=str(ppt_p))
                self.assertEqual(val_ppt["status"], "success", msg=val_ppt)

                xls_view = await svc.office_cli("view", path=str(xls_p), view_mode="text")
                self.assertEqual(xls_view["status"], "success", msg=xls_view)
                self.assertIn("85", json.dumps(xls_view))

                # 3. Ensure resident lock was released -> dev.read_document reads immediately without lock error
                rd_doc = await svc.read_document(str(doc_p), mode="content", unit_start=1, unit_end=3)
                self.assertIn("Mata Kuliah", rd_doc["content"])
                rd_ppt = await svc.read_document(str(ppt_p), mode="content", unit_start=1, unit_end=3)
                self.assertIn("Sensor suhu", rd_ppt["content"])

                # 4. Direct dev.office_cli create + batch + validate
                custom_x = out_dir / "custom_budget.xlsx"
                c_res = await svc.office_cli("create", path=str(custom_x))
                self.assertEqual(c_res["status"], "success")
                b_res = await svc.office_cli(
                    "batch",
                    path=str(custom_x),
                    commands=[
                        {"command": "set", "path": "/Sheet1/A1", "props": {"value": "Item", "font.bold": "true"}},
                        {"command": "set", "path": "/Sheet1/B1", "props": {"value": "Total", "font.bold": "true"}},
                        {"command": "set", "path": "/Sheet1/A2", "props": {"value": "Sensor"}},
                        {"command": "set", "path": "/Sheet1/B2", "props": {"value": "150"}},
                        {"command": "set", "path": "/Sheet1/B3", "props": {"value": "250"}},
                        {"command": "set", "path": "/Sheet1/B4", "props": {"formula": "SUM(B2:B3)"}},
                    ],
                )
                self.assertEqual(b_res["status"], "success", msg=b_res)
                v_x = await svc.office_cli("view", path=str(custom_x), view_mode="text")
                self.assertIn("400", json.dumps(v_x))

            asyncio.run(_check_live_officecli())

    def test_hidden_node_credentials_and_autonomous_secure_login(self) -> None:
        secret_pw = "RahasiaKampus!2026"
        new_pw = "SandiBaru!999"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "Output"
            out_dir.mkdir()
            db = XiaoDeskDatabase(root / "creds.db")
            try:
                fake_ego = _QueueEgo(out_dir)
                fake_ego.set_node_credential_resolver(db.resolve_node_credential)

                # 1. Save workflow URL node with login_email + login_password -> encrypted DPAPI, never returned plaintext
                wf = db.save_workflow(
                    name="Portal Kuliah Auto Login",
                    nodes=[
                        {
                            "nd_id": "nd_edlink",
                            "node_type": "url",
                            "label": "Buka Edlink",
                            "config": {
                                "url": "https://edlink.id/classes",
                                "space": "edlink-kelas",
                                "space_locked": True,
                                "login_email": "mhs@gmail.com",
                                "login_password": secret_pw,
                            },
                            "prompt": "Cek daftar tugas kuliah",
                        }
                    ],
                    edges=[],
                )
                wf_json = json.dumps(wf)
                self.assertNotIn(secret_pw, wf_json)
                node_cfg = wf["nodes"][0]["config"]
                self.assertEqual(node_cfg["login_email"], "mhs@gmail.com")
                self.assertTrue(node_cfg["has_login_password"])
                self.assertNotIn("login_password", node_cfg)
                self.assertNotIn(secret_pw, json.dumps(db.get_node_credential_meta("nd_edlink")))

                # Re-saving without typing password preserves existing DPAPI password
                wf2 = db.save_workflow(wf_id=wf["wf_id"], name=wf["name"], nodes=wf["nodes"], edges=[])
                self.assertTrue(wf2["nodes"][0]["config"]["has_login_password"])
                self.assertEqual(db.resolve_node_credential("nd_edlink")["password"], secret_pw)

                # 2. ego.secure_login uses nd_id -> picks account -> passes secret via extra_env only -> never in scripts or output
                fake_ego.queue.extend([
                    {"status": "success", "space": "edlink-kelas", "page_label": "p1", "title": "Login", "url": "https://edlink.id/login", "text": "Masuk dengan Google", "hasPassword": False, "googleBtn": True, "email": ""},
                    {"status": "success", "stage": "google_accounts", "clicked": {"text": "masuk dengan google"}, "url": "https://accounts.google.com/v3/signin/accountchooser", "title": "Pilih akun", "has_password": False, "text": "pilih akun", "emails": ["mhs@gmail.com"], "space": "edlink-kelas", "page_label": "p1"},
                    {"status": "success", "clicked_account": True, "url": "https://accounts.google.com/v3/signin/challenge/pwd", "title": "Masukkan sandi", "has_password": True, "text": "masukkan kata sandi", "space": "edlink-kelas", "page_label": "p1"},
                    {"status": "success", "email_filled": False, "password_filled": True, "submitted": True, "url": "https://edlink.id/classes", "title": "Edlink Classes", "has_password": False, "has_captcha": False, "has_2fa": False, "invalid_credentials": False, "text": "daftar kelas", "space": "edlink-kelas", "page_label": "p1"},
                    {"status": "success", "space": "edlink-kelas", "page_label": "p1", "title": "Edlink Classes", "url": "https://edlink.id/classes", "text": "Daftar Kelas & Tugas", "hasPassword": False, "googleBtn": False, "email": "mhs@gmail.com"},
                ])
                sec_res = asyncio.run(fake_ego.secure_login(nd_id="nd_edlink", space="edlink-kelas", page_label="p1"))
                self.assertEqual(sec_res["status"], "success")
                self.assertTrue(sec_res["logged_in"])
                self.assertTrue(sec_res["used_saved_password"])
                self.assertTrue(sec_res["password_hidden"])
                self.assertNotIn(secret_pw, json.dumps(sec_res))
                self.assertNotIn(secret_pw, "\n".join(fake_ego.scripts))
                self.assertIn(secret_pw, fake_ego.secrets)

                # Verify real one-time loopback secret server serves secret strictly ONCE
                import urllib.error as _ue
                import urllib.request as _ur
                from src.mcp.tools.ego.service import _OneTimeSecretServer

                with _OneTimeSecretServer(secret_pw) as sec_srv:
                    with self.assertRaises(_ue.HTTPError) as wrong_ctx:
                        _ur.urlopen(sec_srv.url.rsplit("=", 1)[0] + "=wrong_tok", timeout=4)
                    self.assertEqual(wrong_ctx.exception.code, 403)
                    with _ur.urlopen(sec_srv.url, timeout=4) as r_ok:
                        self.assertEqual(r_ok.read().decode("utf-8"), secret_pw)
                    with self.assertRaises(_ue.HTTPError) as replay_ctx:
                        _ur.urlopen(sec_srv.url, timeout=4)
                    self.assertEqual(replay_ctx.exception.code, 403)

                # 3. WorkflowRunner detects expired session on URL node -> triggers auto_node_login -> hands authenticated page to AI plan phase
                class _RunnerLoginFakeEgo:
                    def __init__(self) -> None:
                        self.open_calls = 0
                        self.login_calls: list[dict] = []

                    async def open_url(self, target: str, **kwargs):
                        self.open_calls += 1
                        return {
                            "status": "success",
                            "space": kwargs.get("space") or "edlink-kelas",
                            "page_label": "p1",
                            "url": "https://edlink.id/login",
                            "title": "Login Edlink",
                            "reused_existing": False,
                            "snapshot": '[p1 "Login Edlink"]\nroot\n  button "Masuk dengan Google"',
                        }

                    async def google_login(self, **kwargs):
                        self.login_calls.append(kwargs)
                        return {
                            "status": "success",
                            "logged_in": True,
                            "used_saved_password": True,
                            "password_hidden": True,
                            "state": "logged_in",
                            "url": "https://edlink.id/classes",
                            "title": "Edlink Classes",
                        }

                    async def snapshot(self, **kwargs):
                        return {
                            "status": "success",
                            "url": "https://edlink.id/classes",
                            "title": "Edlink Classes",
                            "snapshot": '[p1 "Edlink Classes"]\nroot\n  heading "Kelas Saya"\n  text "Tugas Smart Home"',
                        }

                runner_ego = _RunnerLoginFakeEgo()
                runner = WorkflowRunner(db=db, output_dir=out_dir, ego_service=runner_ego, wa_client=_SimpleFakeWa())
                run_res = runner.run_workflow_sync(wf["wf_id"], req_id="req_autologin")
                self.assertEqual(len(runner_ego.login_calls), 1)
                self.assertEqual(runner_ego.login_calls[0]["nd_id"], "nd_edlink")
                self.assertEqual(run_res["phase"], "needs_ai_plan")
                step_detail = db.get_run(run_res["run_id"])["steps"][0]
                proof = json.loads(step_detail["proof_json"])
                self.assertTrue(proof["auto_login_used"])
                self.assertTrue(proof["has_login_password"])
                self.assertNotIn(secret_pw, json.dumps(step_detail))

                # 4. Edit password replaces secret; clear_login_password deletes secret
                wf3 = db.save_workflow(
                    wf_id=wf["wf_id"],
                    name=wf["name"],
                    nodes=[{**wf2["nodes"][0], "config": {**wf2["nodes"][0]["config"], "login_password": new_pw}}],
                    edges=[],
                )
                self.assertEqual(db.resolve_node_credential("nd_edlink")["password"], new_pw)
                wf4 = db.save_workflow(
                    wf_id=wf["wf_id"],
                    name=wf["name"],
                    nodes=[{**wf3["nodes"][0], "config": {**wf3["nodes"][0]["config"], "clear_login_password": True}}],
                    edges=[],
                )
                self.assertFalse(wf4["nodes"][0]["config"]["has_login_password"])
                self.assertEqual(db.resolve_node_credential("nd_edlink")["password"], "")
            finally:
                db.close()

    def test_dismiss_notifications_tool_handles_all_popup_layers(self) -> None:
        svc = _QueueEgo(self.out)
        svc.queue.append({
            "status": "success",
            "space": "edlink-kelas",
            "page_label": "p1",
            "url": "https://edlink.id/classes",
            "title": "Edlink Classes",
            "actions": [
                {"layer": "js_dialog", "action": "dismiss"},
                {"layer": "cdp_permission", "permission": "notifications", "setting": "denied", "origin": "https://edlink.id"},
                {"layer": "dom_close_click", "label": "tutup"},
                {"layer": "dom_overlay_hide", "label": "promo-overlay"},
                {"layer": "dom_scroll_unlock"},
                {"layer": "popup_tab_close", "page_label": "p2", "url": "about:blank"},
            ],
            "skipped_security": True,
            "snapshot": '[p1 "Edlink Classes"]\nroot\n  heading "Kelas Saya"',
        })
        res = asyncio.run(svc.dismiss_notifications(space="edlink-kelas", page_label="p1", close_popup_tabs=True, native_ui=False))
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["dismissed_count"], 6)
        self.assertTrue(res["skipped_security"])
        script = svc.scripts[-1]
        self.assertIn("dismissDialog", script)
        self.assertIn("Browser.setPermission", script)
        self.assertIn("isSecurityGate", script)
        self.assertIn("doClosePopupTabs", script)


if __name__ == "__main__":
    unittest.main()
