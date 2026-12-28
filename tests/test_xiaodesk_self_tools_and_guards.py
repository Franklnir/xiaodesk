"""Tests for xiaodesk.* self-help/status/open_panel tools and MCP-delete safety guards."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.mcp.mcp_server import McpServer
from src.mcp.tools.dev.service import DevWorkspaceService
from src.utils.resource_finder import get_project_root


class TestXiaoDeskSelfToolsAndGuards(unittest.IsolatedAsyncioTestCase):
    async def test_help_status_and_open_panel_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            hub_root = Path(tmpdir) / "XiaoDesk"
            srv = McpServer(
                {
                    "mcp_endpoint": "wss://api.xiaozhi.me/mcp/?token=super_secret_token",
                    "home_dir": str(hub_root),
                    "enabled_namespaces": ["xiaodesk", "volume"],
                    "allow_session_guard_hint": False,
                }
            )
            srv.register_tools()
            names = {t.name for t in srv.tools}
            self.assertEqual(names, {"xiaodesk.help", "xiaodesk.status", "xiaodesk.open_panel", "self.audio_speaker.get_volume_status", "self.audio_speaker.set_volume", "self.audio_speaker.get_volume"})
            self.assertNotIn("xiaodesk.delete", names)

            # 1) xiaodesk.help
            r_help = await srv.handle_message(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "xiaodesk.help", "arguments": {}}}
            )
            assert r_help is not None
            help_data = json.loads(r_help["result"]["content"][0]["text"])
            self.assertEqual(help_data["status"], "success")
            cmds = [c["command"] for c in help_data["commands"]]
            self.assertIn("xiaodesk web", cmds)
            self.assertIn("xiaodesk open", cmds)
            self.assertIn("DILARANG", help_data["safety_rule"])

            # 2) xiaodesk.status masks secret token
            r_status = await srv.handle_message(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "xiaodesk.status", "arguments": {}}}
            )
            assert r_status is not None
            raw_status = r_status["result"]["content"][0]["text"]
            self.assertNotIn("super_secret_token", raw_status)
            status_data = json.loads(raw_status)
            self.assertTrue(status_data["endpoint_configured"])
            self.assertEqual(status_data["active_tools"], 6)

            # 3) xiaodesk.open_panel blocks delete target!
            r_del = await srv.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "xiaodesk.open_panel", "arguments": {"target": "delete"}},
                }
            )
            assert r_del is not None
            del_data = json.loads(r_del["result"]["content"][0]["text"])
            self.assertEqual(del_data["status"], "error")
            self.assertIn("dilarang", del_data["message"].lower())

            # 4) xiaodesk.open_panel web starts local dashboard & opens browser (mocked)
            with mock.patch("src.mcp.tools.xiaodesk.register.webbrowser.open") as mock_wb:
                r_web = await srv.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "xiaodesk.open_panel", "arguments": {"target": "web"}},
                    }
                )
            assert r_web is not None
            web_data = json.loads(r_web["result"]["content"][0]["text"])
            self.assertEqual(web_data["status"], "success")
            self.assertTrue(web_data["url"].startswith("http://127.0.0.1:"))
            mock_wb.assert_called_once_with(web_data["url"])
            srv._dashboard_handle.stop()

            # 5) xiaodesk.open_panel output opens folder (mocked)
            with mock.patch("src.mcp.tools.xiaodesk.register.open_in_file_manager", return_value=True) as mock_fm:
                r_out = await srv.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {"name": "xiaodesk.open_panel", "arguments": {"target": "output"}},
                    }
                )
            assert r_out is not None
            out_data = json.loads(r_out["result"]["content"][0]["text"])
            self.assertEqual(out_data["status"], "success")
            mock_fm.assert_called_once()

    async def test_dev_blocks_mcp_delete_and_protects_xiaodesk_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = DevWorkspaceService(workspace=Path(tmpdir))
            blocked_cmds = (
                "xiaodesk delete",
                "xiaodesk.cmd delete-mcp",
                "xiaodesk clear-mcp",
                "xiaodesk remove-mcp",
                "xiaodesk hapus-mcp",
                "xiaodesk reset-mcp",
                "python main.py delete",
                'python "C:/foo/main.py" clear-mcp',
            )
            for cmd in blocked_cmds:
                with self.assertRaises(ValueError, msg=f"Should block: {cmd}") as ctx:
                    await svc.run_command(cmd)
                self.assertIn("xiaodesk delete", str(ctx.exception).lower())

            # Safe read-only status/echo is NOT blocked.
            ok_res = await svc.run_command("python -c \"print('safe')\"")
            self.assertEqual(ok_res["exit_code"], 0)

            # XiaoDesk's own config.json and .env are protected from read/write/edit.
            root = get_project_root()
            for protected_file in (root / "config.json", root / ".env"):
                with self.assertRaises(ValueError):
                    await svc.write_file(str(protected_file), "{}")
                with self.assertRaises(ValueError):
                    await svc.edit_file(str(protected_file), "a", "b")
                with self.assertRaises(ValueError):
                    await svc.read_file(str(protected_file))

            # User's OWN unrelated project config.json inside workspace is STILL allowed!
            user_cfg = await svc.write_file("my_app/config.json", '{"ok": true}')
            self.assertEqual(user_cfg["status"], "success")


if __name__ == "__main__":
    unittest.main()
