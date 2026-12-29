"""Unit tests for smart start, delete, update, status, and GUI Hapus MCP button."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as app_main
from src.mcp.mcp_server import McpServer
from src.utils.mcp_config import clear_saved_mcp_endpoint, detect_endpoint_source


class TestCliAndMcpLifecycle(unittest.TestCase):
    def test_detect_endpoint_source_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text(
                "# comment\nXIAOZHI_MCP_ENDPOINT=wss://from-dotenv/mcp/?token=dot\nOTHER=1\n",
                encoding="utf-8",
            )
            cfg = {"mcp_endpoint": "wss://from-config/mcp/?token=cfg"}
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("XIAOZHI_MCP_ENDPOINT", None)
                os.environ.pop("MCP_ENDPOINT", None)

                url, src = detect_endpoint_source("wss://from-cli/mcp/?token=cli", cfg, env_path=env_file)
                self.assertEqual(src, "--endpoint")
                self.assertEqual(url, "wss://from-cli/mcp/?token=cli")

                url, src = detect_endpoint_source(None, cfg, env_path=env_file)
                self.assertEqual(src, ".env:XIAOZHI_MCP_ENDPOINT")
                self.assertEqual(url, "wss://from-dotenv/mcp/?token=dot")

                url, src = detect_endpoint_source(None, cfg, env_path=None)
                self.assertEqual(src, "config.json")
                self.assertEqual(url, "wss://from-config/mcp/?token=cfg")

    def test_clear_saved_mcp_endpoint_preserves_other_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            env_path = Path(tmpdir) / ".env"
            cfg = {
                "mcp_endpoint": "wss://api.xiaozhi.me/mcp/?token=secret123",
                "auto_connect": True,
                "enabled_namespaces": ["desktop", "ego"],
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            env_path.write_text(
                "# header comment\n"
                "XIAOZHI_MCP_ENDPOINT=wss://api.xiaozhi.me/mcp/?token=envsecret\n"
                "CUSTOM_KEY=keep_me\n",
                encoding="utf-8",
            )

            with mock.patch.dict(os.environ, {"XIAOZHI_MCP_ENDPOINT": "wss://api.xiaozhi.me/mcp/?token=envsecret"}, clear=False):
                cleared = clear_saved_mcp_endpoint(cfg_path, cfg, env_path=env_path)

            self.assertIn("config.json", cleared)
            self.assertTrue(any(item.startswith(".env") for item in cleared))
            self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8"))["mcp_endpoint"], "")
            self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8"))["enabled_namespaces"], ["desktop", "ego"])
            env_after = env_path.read_text(encoding="utf-8")
            self.assertIn("# header comment", env_after)
            self.assertIn("CUSTOM_KEY=keep_me", env_after)
            self.assertIn("XIAOZHI_MCP_ENDPOINT=", env_after)
            self.assertNotIn("envsecret", env_after)

    def test_smart_start_delete_cycle_and_gui_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            cfg_path = tmp_root / "config.json"
            cfg_path.write_text(
                json.dumps({"mcp_endpoint": "", "home_dir": str(tmp_root / "Hub"), "enabled_namespaces": ["volume"]}),
                encoding="utf-8",
            )

            with (
                mock.patch.object(app_main, "get_project_root", return_value=tmp_root),
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch("src.ui.gui_app.launch_gui", return_value=0) as mock_gui,
                mock.patch("src.desktop_app.worker.get_live_worker", return_value=None),
                mock.patch.object(app_main, "run_worker_command", return_value=0) as mock_term,
            ):
                os.environ.pop("XIAOZHI_MCP_ENDPOINT", None)
                os.environ.pop("MCP_ENDPOINT", None)

                # 1) Empty MCP -> opens GUI
                rc = app_main.main(["start", "--config", str(cfg_path)])
                self.assertEqual(rc, 0)
                self.assertEqual(mock_gui.call_count, 1)
                self.assertEqual(mock_term.call_count, 0)

                # 2) Save MCP -> start runs directly in terminal (NO GUI)
                cfg_path.write_text(
                    json.dumps(
                        {
                            "mcp_endpoint": "wss://api.xiaozhi.me/mcp/?token=tok_hidden",
                            "home_dir": str(tmp_root / "Hub"),
                            "enabled_namespaces": ["volume"],
                        }
                    ),
                    encoding="utf-8",
                )
                rc = app_main.main(["start", "--config", str(cfg_path)])
                self.assertEqual(rc, 0)
                self.assertEqual(mock_gui.call_count, 1)
                self.assertEqual(mock_term.call_count, 1)

                # 3) status masks token
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = app_main.main(["status", "--config", str(cfg_path)])
                self.assertEqual(rc, 0)
                out = buf.getvalue()
                self.assertIn("TERSIMPAN", out)
                self.assertNotIn("tok_hidden", out)

                # 4) Explicit 'gui' still opens GUI even when MCP is saved
                rc = app_main.main(["gui", "--config", str(cfg_path)])
                self.assertEqual(rc, 0)
                self.assertEqual(mock_gui.call_count, 2)

                # 5) 'delete' removes MCP -> next 'start' opens GUI again!
                buf_del = io.StringIO()
                with redirect_stdout(buf_del):
                    rc = app_main.main(["delete", "--config", str(cfg_path)])
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8"))["mcp_endpoint"], "")

                rc = app_main.main(["start", "--config", str(cfg_path)])
                self.assertEqual(rc, 0)
                self.assertEqual(mock_gui.call_count, 3)
                self.assertEqual(mock_term.call_count, 1)

    def test_update_command_keeps_mcp_and_runs_expected_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_root = Path(tmpdir)
            (fake_root / ".git").mkdir()
            (fake_root / "requirements.txt").write_text("websockets>=11.0.3\n", encoding="utf-8")
            cfg_path = fake_root / "config.json"
            cfg_path.write_text(
                json.dumps({"mcp_endpoint": "wss://api.xiaozhi.me/mcp/?token=keep"}),
                encoding="utf-8",
            )

            with (
                mock.patch.object(app_main, "get_project_root", return_value=fake_root),
                mock.patch.object(app_main.subprocess, "call", return_value=0) as mock_call,
            ):
                rc = app_main.main(["update"])

            self.assertEqual(rc, 0)
            self.assertEqual(mock_call.call_count, 2)
            self.assertEqual(mock_call.call_args_list[0].args[0], ["git", "pull", "--ff-only"])
            pip_cmd = mock_call.call_args_list[1].args[0]
            self.assertIn("pip", pip_cmd)
            self.assertIn("--upgrade", pip_cmd)
            self.assertEqual(
                json.loads(cfg_path.read_text(encoding="utf-8"))["mcp_endpoint"],
                "wss://api.xiaozhi.me/mcp/?token=keep",
            )

            # --no-deps skips pip upgrade
            with (
                mock.patch.object(app_main, "get_project_root", return_value=fake_root),
                mock.patch.object(app_main.subprocess, "call", return_value=0) as mock_call2,
            ):
                rc = app_main.main(["update", "--no-deps"])
            self.assertEqual(rc, 0)
            self.assertEqual(mock_call2.call_count, 1)

    def test_gui_delete_mcp_button(self) -> None:
        import tkinter as tk
        from src.ui.gui_app import XiaoVoxGuiApp

        srv = McpServer({"enabled_namespaces": ["volume"]})
        srv.register_tools()

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            env_path = Path(tmpdir) / ".env"
            saved_url = "wss://api.xiaozhi.me/mcp/?token=guitok"
            cfg = {"mcp_endpoint": saved_url, "auto_connect": False, "enabled_namespaces": ["volume"]}
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            env_path.write_text(f"XIAOZHI_MCP_ENDPOINT={saved_url}\n", encoding="utf-8")

            try:
                app = XiaoVoxGuiApp(
                    config_path=cfg_path,
                    config=cfg,
                    server=srv,
                    initial_endpoint=saved_url,
                )
            except tk.TclError as exc:
                self.skipTest(f"No GUI display available: {exc}")
                return

            try:
                app.root.withdraw()
                self.assertEqual(str(app.delete_mcp_btn.cget("state")), "normal")
                deleted = app.delete_mcp_now(confirm=False)
                self.assertTrue(deleted)
                self.assertEqual(app.endpoint_var.get(), "")
                self.assertEqual(str(app.delete_mcp_btn.cget("state")), "disabled")
                self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8"))["mcp_endpoint"], "")
                self.assertNotIn("guitok", env_path.read_text(encoding="utf-8"))
            finally:
                import gc
                app._on_close()
                del app
                gc.collect()


if __name__ == "__main__":
    unittest.main()
