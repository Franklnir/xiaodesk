"""Tests for Ego Lite-only browser policy, foreground focus, space controls, reuse, screenshot, and History briefing."""

from __future__ import annotations

import functools
import http.server
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.mcp.mcp_server import McpServer
from src.mcp.tools.app.launcher import launch_application
from src.mcp.tools.app.utils import classify_browser_request
from src.mcp.tools.desktop.service import DesktopControlService
from src.mcp.tools.ego.service import EgoBrowserService, _build_reuse_hint_words
from src.mcp.tools.memory.service import MemoryVaultService
from src.mcp.tools.skills.service import SkillMemoryService
from src.utils.platform_support import EGO_DOWNLOAD_URL, find_ego_binary


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass


class TestBrowserPolicyAndHistoryUnit(unittest.IsolatedAsyncioTestCase):
    def test_classify_browser_request(self) -> None:
        self.assertEqual(classify_browser_request("browser"), "ego")
        self.assertEqual(classify_browser_request("Peramban"), "ego")
        self.assertEqual(classify_browser_request("Ego Lite"), "ego")
        self.assertEqual(classify_browser_request("ego-lite"), "ego")
        self.assertEqual(classify_browser_request("Chrome"), "other_browser")
        self.assertEqual(classify_browser_request("Microsoft Edge Beta"), "other_browser")
        self.assertEqual(classify_browser_request("Firefox"), "other_browser")
        self.assertEqual(classify_browser_request("Notepad"), "app")
        self.assertEqual(classify_browser_request("Windows Terminal"), "app")

    async def test_launch_blocks_other_browsers(self) -> None:
        res = await launch_application({"app_name": "Google Chrome"})
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "error")
        self.assertIn("Ego Lite", res["message"])

    async def test_launch_browser_missing_ego_returns_download_url(self) -> None:
        with (
            mock.patch("src.mcp.tools.app.launcher.find_ego_gui_binary", return_value=None),
            mock.patch("src.mcp.tools.app.launcher.find_ego_binary", return_value=None),
        ):
            res = await launch_application({"app_name": "browser"})
        self.assertFalse(res["success"])
        self.assertEqual(res["download_url"], EGO_DOWNLOAD_URL)
        self.assertIn(EGO_DOWNLOAD_URL, res["message"])

    async def test_launch_browser_opens_and_focuses_ego(self) -> None:
        with (
            mock.patch("src.mcp.tools.app.launcher.find_ego_gui_binary", return_value=r"C:\Fake\ego.exe"),
            mock.patch("src.mcp.tools.app.launcher._launch_by_name", return_value=True) as mock_launch,
            mock.patch("src.mcp.tools.app.launcher._try_focus_launched", return_value=True) as mock_focus,
        ):
            res = await launch_application({"app_name": "browser"})
        self.assertTrue(res["success"])
        self.assertTrue(res["focused"])
        self.assertEqual(res["app"], "Ego Lite")
        mock_launch.assert_awaited_once_with(r"C:\Fake\ego.exe")
        mock_focus.assert_awaited_once()

    async def test_desktop_open_file_url_policy(self) -> None:
        svc = DesktopControlService(enable_esc_listener=False)
        with self.assertRaises(ValueError) as ctx:
            await svc.open_file("https://example.com", app_name="chrome")
        self.assertIn("Ego Lite", str(ctx.exception))

        with mock.patch("src.utils.platform_support.find_ego_gui_binary", return_value=None):
            with self.assertRaises(ValueError) as ctx2:
                await svc.open_file("https://example.com")
        self.assertIn(EGO_DOWNLOAD_URL, str(ctx2.exception))

    def test_reuse_hint_words(self) -> None:
        hints = _build_reuse_hint_words("https://www.shopee.co.id/cart", "shopee", "Shopee Indonesia")
        self.assertIn("shopee", hints)
        self.assertIn("shopee.co.id", hints)

    async def test_recent_ego_history_in_memory_get_recent_redacts_query(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            prof = root / "ego" / "Profile 1"
            prof.mkdir(parents=True)
            hist = prof / "History"
            con = sqlite3.connect(str(hist))
            con.execute(
                "CREATE TABLE urls (url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER, hidden INTEGER)"
            )
            # 2026-12-28T12:00:00Z approx in Chromium microseconds
            con.executemany(
                "INSERT INTO urls VALUES (?, ?, ?, ?, ?)",
                [
                    ("https://shopee.co.id/cart?token=secret123", "Keranjang Shopee", 5, 13442932800000000, 0),
                    ("https://accounts.google.com/signin", "Sign in", 9, 13442932900000000, 0),
                    ("https://docs.python.org/3/", "Python Docs", 3, 13442932000000000, 0),
                ],
            )
            con.commit()
            con.close()

            skill_mem = SkillMemoryService(store_path=root / "skills.json", ego_user_data_dir=root / "ego")
            mem = MemoryVaultService(vault_dir=root / "vault", log_dir=root / "logs", output_dir=root / "out", skill_memory=skill_mem)
            brief = await mem.get_recent(days=1)
            ego_hist = brief["ego_recent_history"]
            self.assertEqual(len(ego_hist), 2)
            self.assertEqual(ego_hist[0]["title"], "Keranjang Shopee")
            self.assertEqual(ego_hist[0]["url"], "https://shopee.co.id/cart")
            self.assertNotIn("secret123", json.dumps(brief))

    async def test_close_space_guards_user_space_without_confirm(self) -> None:
        svc = EgoBrowserService(binary_path="fake-ego")
        captured: list[str] = []

        async def _fake_run(script: str, timeout: int = 45) -> dict:
            captured.append(script)
            return {
                "status": "confirmation_required",
                "space_id": 0,
                "space": "0",
            }

        with mock.patch.object(svc, "_run_mjs", side_effect=_fake_run):
            res = await svc.close_space("0", confirm_close_user_tabs=False)
        self.assertEqual(res["status"], "confirmation_required")
        self.assertIn("confirmation_required", captured[0])
        self.assertIn("false", captured[0])


class TestEgoUxLive(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        if not find_ego_binary():
            self.skipTest("Ego Lite (ego-browser) is not installed on this machine.")
        self._tmpdir = tempfile.TemporaryDirectory()
        root = Path(self._tmpdir.name)
        (root / "index.html").write_text(
            "<!doctype html><html><head><title>Reuse Test</title></head>"
            "<body><h1>Halaman Uji Reuse</h1><a href='/page2.html'>Lanjut</a></body></html>",
            encoding="utf-8",
        )
        (root / "page2.html").write_text(
            "<!doctype html><html><head><title>Reuse Page 2</title></head>"
            "<body><h1>Halaman Dua</h1></body></html>",
            encoding="utf-8",
        )
        self._out_dir = root / "output"
        handler = functools.partial(_QuietHandler, directory=str(root))
        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        self._base_url = f"http://127.0.0.1:{self._port}"
        self._space = "xiaovox-ux-test"
        self._srv = McpServer(
            {
                "enabled_namespaces": ["ego"],
                "output_dir": str(self._out_dir),
                "allow_session_guard_hint": False,
            }
        )
        self._srv.register_tools()

    async def asyncTearDown(self) -> None:
        if hasattr(self, "_srv"):
            try:
                await self._call("ego.close_space", {"space": self._space, "confirm_close_user_tabs": False})
            except Exception:
                pass
            try:
                from src.mcp.tools.skills.service import SkillMemoryService

                mem = SkillMemoryService()
                with mem._lock:
                    data = mem._load_store()
                    data["memory"] = [
                        m for m in data["memory"]
                        if not str(m.get("target") or "").startswith(self._base_url)
                    ]
                    mem._save_store(data)
            except Exception:
                pass
        if hasattr(self, "_httpd"):
            self._httpd.shutdown()
            self._httpd.server_close()
        if hasattr(self, "_tmpdir"):
            self._tmpdir.cleanup()

    async def _call(self, name: str, arguments: dict) -> dict:
        resp = await self._srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        assert resp is not None
        self.assertNotIn("error", resp, msg=str(resp))
        result = resp["result"]
        self.assertFalse(result["isError"], msg=str(result))
        return json.loads(result["content"][0]["text"])

    async def test_reuse_tab_spaces_focus_screenshot_and_close(self) -> None:
        # 1) Open initial page
        opened = await self._call(
            "ego.open",
            {
                "url": f"{self._base_url}/index.html",
                "space": self._space,
                "bring_to_front": False,
            },
        )
        self.assertEqual(opened["status"], "success", msg=str(opened))
        self.assertFalse(opened.get("reused_existing"))

        # Set JS marker & navigate to /page2.html to simulate user browsing deeper on same host
        await self._call(
            "ego.act",
            {
                "space": self._space,
                "action": "eval",
                "value": "window.__KEEP_STATE__ = 'STILL_HERE'; true;",
                "snapshot_after": False,
            },
        )

        # 2) Call ego.open again on same host -> MUST reuse without reloading!
        reused = await self._call(
            "ego.open",
            {
                "url": f"{self._base_url}/",
                "space": self._space,
                "reuse_existing": True,
                "bring_to_front": False,
            },
        )
        self.assertEqual(reused["status"], "success", msg=str(reused))
        self.assertTrue(reused.get("reused_existing"), msg=str(reused))
        marker = await self._call(
            "ego.act",
            {
                "space": self._space,
                "action": "eval",
                "value": "window.__KEEP_STATE__",
                "snapshot_after": False,
            },
        )
        self.assertEqual(marker["eval_result"], "STILL_HERE")

        # 3) ego.spaces lists enriched index + display_label
        sp = await self._call("ego.spaces", {})
        self.assertEqual(sp["status"], "success", msg=str(sp))
        mine = [s for s in sp["spaces"] if s.get("name") == self._space]
        self.assertEqual(len(mine), 1)
        self.assertGreaterEqual(mine[0]["index"], 1)
        self.assertIn(self._space, mine[0]["display_label"])

        # 4) ego.focus_space works by name
        foc = await self._call(
            "ego.focus_space",
            {"space": self._space, "snapshot": False, "bring_to_front": False},
        )
        self.assertEqual(foc["status"], "success", msg=str(foc))
        self.assertEqual(foc["space"], self._space)

        # 5) ego.screenshot saves PNG inside output_dir/Screenshots (and sanitizes traversal!)
        shot = await self._call(
            "ego.screenshot",
            {"space": self._space, "filename": "../../escape_attempt"},
        )
        self.assertEqual(shot["status"], "success", msg=str(shot))
        shot_path = Path(shot["path"])
        self.assertTrue(shot_path.is_file())
        self.assertGreater(shot["size_bytes"], 100)
        self.assertEqual(shot_path.parent.resolve(), (self._out_dir / "Screenshots").resolve())
        self.assertEqual(shot_path.name, "escape_attempt.png")

        # 6) ego.close_space closes our agent-only test space cleanly
        closed = await self._call("ego.close_space", {"space": self._space})
        self.assertEqual(closed["status"], "success", msg=str(closed))


if __name__ == "__main__":
    unittest.main()
