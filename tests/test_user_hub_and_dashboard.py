"""Tests for unified Documents/XiaoDesk hub, local web dashboard, GUI buttons, and CLI commands."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as app_main
from src.mcp.mcp_server import McpServer
from src.ui.web_dashboard import DashboardHandle, create_dashboard_server
from src.utils.user_hub import categorize_output_file, ensure_user_hub, scan_output_files


class TestUserHubAndDashboard(unittest.IsolatedAsyncioTestCase):
    async def test_unified_hub_output_tracking_and_search(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            hub_root = Path(tmpdir) / "XiaoDesk"
            cfg = {
                "home_dir": str(hub_root),
                "enabled_namespaces": ["dev", "memory"],
                "allow_session_guard_hint": False,
            }
            paths = ensure_user_hub(cfg)
            for sub in ("PDF", "Excel", "Audit", "Docs", "Lainnya"):
                self.assertTrue((paths["output"] / sub).is_dir())
            self.assertEqual(categorize_output_file("laporan_audit_2026.xlsx"), "Audit")
            self.assertEqual(categorize_output_file("rekap.pdf"), "PDF")
            self.assertEqual(categorize_output_file("penjualan.xlsx"), "Excel")
            self.assertEqual(categorize_output_file("ringkasan.md"), "Docs")
            self.assertEqual(categorize_output_file("helper.py"), "Lainnya")

            srv = McpServer(cfg)
            srv.register_tools()

            # Write a generated Audit/Markdown report using relative path -> lands in Output/Audit/
            w_res = await srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "dev.write_file",
                        "arguments": {
                            "path": "Audit/audit_desember.md",
                            "content": "# Audit Desember\nToken tes: token=rahasia999\n",
                        },
                    },
                }
            )
            assert w_res is not None
            payload = json.loads(w_res["result"]["content"][0]["text"])
            self.assertEqual(payload["status"], "success")
            saved_file = Path(payload["path"])
            self.assertTrue(saved_file.is_file())
            self.assertTrue(str(saved_file).startswith(str(paths["output"])))

            # Confirm files/recent.md updated inside Riwayat/
            recent_md = (paths["vault"] / "files" / "recent.md").read_text(encoding="utf-8")
            self.assertIn("audit_desember.md", recent_md)

            # Confirm memory.get_recent & memory.search discover the generated file!
            g_res = await srv.handle_message(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory.get_recent", "arguments": {}}}
            )
            assert g_res is not None
            brief = json.loads(g_res["result"]["content"][0]["text"])
            self.assertEqual(Path(brief["output_dir"]).resolve(), paths["output"].resolve())
            self.assertEqual(brief["recent_output_files"][0]["name"], "audit_desember.md")
            self.assertEqual(brief["recent_output_files"][0]["category"], "Audit")

            s_res = await srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "memory.search", "arguments": {"query": "audit_desember"}},
                }
            )
            assert s_res is not None
            found = json.loads(s_res["result"]["content"][0]["text"])
            self.assertEqual(found["output_files"][0]["name"], "audit_desember.md")

            # Confirm tool_calls.jsonl wrote inside Log/ with secret redacted!
            log_text = (paths["logs"] / "tool_calls.jsonl").read_text(encoding="utf-8")
            self.assertIn("audit_desember.md", log_text)
            self.assertNotIn("rahasia999", log_text)

    def test_web_dashboard_endpoints_and_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            hub_root = Path(tmpdir) / "XiaoDesk"
            cfg = {"home_dir": str(hub_root)}
            paths = ensure_user_hub(cfg)
            pdf_file = paths["output"] / "PDF" / "laporan.pdf"
            pdf_file.write_bytes(b"%PDF-1.4 test")
            note_file = paths["vault"] / "notes" / "catatan.md"
            note_file.parent.mkdir(parents=True, exist_ok=True)
            note_file.write_text("---\ntitle: \"Catatan Uji\"\n---\n\nIsi token=secret_abc\n", encoding="utf-8")
            (paths["logs"] / "tool_calls.jsonl").write_text(
                json.dumps(
                    {
                        "ts": "2026-12-28 12:00:00",
                        "tool": "ego.open",
                        "status": "success",
                        "duration_ms": 120,
                        "summary": "url=https://contoh.id/?token=tok_leak",
                        "error": "",
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "ts": "2026-12-28 12:01:00",
                        "tool": "dev.read_file",
                        "status": "failed",
                        "duration_ms": 10,
                        "summary": "path=nope.txt",
                        "error": "password=pw_leak",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            httpd = create_dashboard_server(cfg, port=0)
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1) HTML page
                html = urllib.request.urlopen(f"{base}/", timeout=5).read().decode("utf-8")
                self.assertIn("XiaoDesk Dashboard", html)
                self.assertIn("Salin Log", html)

                # 2) Summary API (secrets redacted!)
                summary = json.loads(urllib.request.urlopen(f"{base}/api/summary", timeout=5).read().decode("utf-8"))
                self.assertEqual(summary["files"][0]["name"], "laporan.pdf")
                self.assertEqual(summary["notes"][0]["title"], "Catatan Uji")
                self.assertEqual(len(summary["logs"]), 2)
                raw_sum = json.dumps(summary)
                self.assertNotIn("tok_leak", raw_sum)
                self.assertNotIn("pw_leak", raw_sum)

                # 3) Note read + secret redaction + path traversal blocked
                note_data = json.loads(
                    urllib.request.urlopen(f"{base}/api/note?path=notes/catatan.md", timeout=5).read().decode("utf-8")
                )
                self.assertNotIn("secret_abc", note_data["content"])
                with self.assertRaises(urllib.error.HTTPError) as ctx_trav:
                    urllib.request.urlopen(f"{base}/api/note?path=../../Windows/win.ini", timeout=5)
                self.assertEqual(ctx_trav.exception.code, 400)

                # 4) POST /api/open validates path & calls OS opener only for safe paths
                req_bad = urllib.request.Request(
                    f"{base}/api/open",
                    data=json.dumps({"kind": "output", "rel_path": "../../etc/passwd"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_open_bad:
                    urllib.request.urlopen(req_bad, timeout=5)
                self.assertEqual(ctx_open_bad.exception.code, 400)

                with mock.patch("src.ui.web_dashboard.open_in_file_manager", return_value=True) as mock_open:
                    req_ok = urllib.request.Request(
                        f"{base}/api/open",
                        data=json.dumps({"kind": "output", "rel_path": "PDF/laporan.pdf", "select": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    res_ok = json.loads(urllib.request.urlopen(req_ok, timeout=5).read().decode("utf-8"))
                    self.assertEqual(res_ok["status"], "success")
                    mock_open.assert_called_once()

                # 5) Spoofed Host header rejected
                req_host = urllib.request.Request(f"{base}/api/summary", headers={"Host": "evil.example.com"})
                with self.assertRaises(urllib.error.HTTPError) as ctx_host:
                    urllib.request.urlopen(req_host, timeout=5)
                self.assertEqual(ctx_host.exception.code, 403)
            finally:
                httpd.shutdown()
                httpd.server_close()

            # Test DashboardHandle lifecycle
            handle = DashboardHandle(cfg)
            url = handle.ensure_started()
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            self.assertEqual(handle.ensure_started(), url)
            handle.stop()

    def test_cli_open_logs_history_status_and_gui_copy_log(self) -> None:
        import tkinter as tk
        from src.ui.gui_app import XiaoVoxGuiApp

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            hub_root = root / "XiaoDesk"
            cfg_path = root / "config.json"
            cfg = {"mcp_endpoint": "", "home_dir": str(hub_root), "enabled_namespaces": ["volume"]}
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            paths = ensure_user_hub(cfg)
            (paths["output"] / "Excel" / "rekap.xlsx").write_bytes(b"PK-fake-xlsx")
            (paths["logs"] / "tool_calls.jsonl").write_text(
                json.dumps({"ts": "2026-12-28 10:00:00", "tool": "ego.open", "status": "success", "duration_ms": 99, "summary": "url=https://a.id/?token=secret1", "error": ""})
                + "\n"
                + json.dumps({"ts": "2026-12-28 10:01:00", "tool": "dev.read_file", "status": "failed", "duration_ms": 12, "summary": "path=missing.md", "error": "not found"})
                + "\n",
                encoding="utf-8",
            )

            # status shows unified paths
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = app_main.main(["status", "--config", str(cfg_path)])
            self.assertEqual(rc, 0)
            self.assertIn(str(paths["output"]), buf.getvalue())

            # open mocked
            with mock.patch.object(app_main, "open_in_file_manager", return_value=True) as mock_fm:
                self.assertEqual(app_main.main(["open", "output", "--config", str(cfg_path)]), 0)
                mock_fm.assert_called_once()
                self.assertEqual(app_main.main(["open", "bogus", "--config", str(cfg_path)]), 2)

            # logs --failed + redaction + --copy mocked
            buf_logs = io.StringIO()
            with (
                redirect_stdout(buf_logs),
                mock.patch.object(app_main, "copy_text_to_clipboard", return_value=True) as mock_cp,
            ):
                rc = app_main.main(["logs", "--failed", "--copy", "--config", str(cfg_path)])
            self.assertEqual(rc, 0)
            self.assertIn("missing.md", buf_logs.getvalue())
            self.assertNotIn("ego.open", buf_logs.getvalue())
            mock_cp.assert_called_once()

            buf_all = io.StringIO()
            with redirect_stdout(buf_all):
                self.assertEqual(app_main.main(["logs", "--config", str(cfg_path)]), 0)
            self.assertNotIn("secret1", buf_all.getvalue())

            # history lists generated file
            buf_hist = io.StringIO()
            with redirect_stdout(buf_hist):
                self.assertEqual(app_main.main(["history", "--config", str(cfg_path)]), 0)
            self.assertIn("rekap.xlsx", buf_hist.getvalue())

            # GUI Salin Log button copies visible log text
            srv = McpServer(cfg)
            srv.register_tools()
            try:
                app = XiaoVoxGuiApp(config_path=cfg_path, config=cfg, server=srv, initial_endpoint="")
            except tk.TclError as exc:
                self.skipTest(f"No GUI display available: {exc}")
                return
            try:
                app.root.withdraw()
                app._append_log("Tes baris log GUI")
                app.copy_log_to_clipboard()
                self.assertIn("Tes baris log GUI", app.root.clipboard_get())
            finally:
                import gc
                app._on_close()
                del app
                gc.collect()


if __name__ == "__main__":
    unittest.main()
