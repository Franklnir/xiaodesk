"""Automated tests for XiaoDesk MCP server, WebSocket bridge, and stdio bridge."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import websockets
from websockets.http11 import Response

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.bridge.ws_bridge import (
    mask_endpoint_url,
    run_websocket_bridge,
    validate_endpoint_url,
)
from src.mcp.mcp_server import McpServer


class TestMcpServerAndBridges(unittest.IsolatedAsyncioTestCase):
    def _make_server(self, **overrides) -> McpServer:
        cfg = {
            "enabled_namespaces": [
                "desktop",
                "app",
                "volume",
                "dev",
                "agent",
                "skills",
                "memory",
                "xiaodesk",
                "automation",
                "ego",
                "cli_anything",
            ],
            "disabled_tools": [],
            "max_tools_list_bytes": 0,
        }
        cfg.update(overrides)
        srv = McpServer(cfg)
        srv.register_tools()
        return srv

    def test_full_tool_registration_count(self) -> None:
        srv = self._make_server()
        counts = srv.namespace_counts()
        self.assertEqual(counts["desktop"], 19)
        self.assertEqual(counts["self.application"], 4)
        self.assertEqual(counts["self.audio_speaker"], 3)
        self.assertEqual(counts["dev"], 8)
        self.assertEqual(counts["agent"], 7)
        self.assertEqual(counts["skills"], 5)
        self.assertEqual(counts["memory"], 5)
        self.assertEqual(counts["xiaodesk"], 3)
        self.assertEqual(counts["automation"], 9)
        self.assertEqual(counts["ego"], 31)
        self.assertEqual(counts["cli_anything"], 5)
        self.assertEqual(len(srv.tools), 99)

    def test_minimal_profile_and_disabled_tools(self) -> None:
        srv = self._make_server(
            enabled_namespaces=["desktop", "app", "volume", "dev"],
            disabled_tools=["dev.run_command", "desktop.lock_screen"],
        )
        names = {t.name for t in srv.tools}
        self.assertEqual(len(srv.tools), 32)
        self.assertNotIn("dev.run_command", names)
        self.assertNotIn("desktop.lock_screen", names)
        self.assertIn("desktop.system_info", names)

    def test_agent_without_skills_namespace(self) -> None:
        srv = self._make_server(enabled_namespaces=["desktop", "agent"])
        self.assertEqual(len(srv.tools), 26)

    async def test_jsonrpc_lifecycle_and_ping(self) -> None:
        srv = self._make_server(enabled_namespaces=["desktop", "volume"])
        init = await srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
            }
        )
        assert init is not None
        self.assertEqual(init["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(init["result"]["serverInfo"]["name"], "xiaodesk")

        notif = await srv.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        self.assertIsNone(notif)

        ping = await srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert ping is not None
        self.assertEqual(ping["result"], {})

        unknown = await srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "bogus/op"})
        assert unknown is not None
        self.assertEqual(unknown["error"]["code"], -32601)

        parse_err = await srv.handle_message("{not-json")
        assert parse_err is not None
        self.assertEqual(parse_err["error"]["code"], -32700)

    async def test_tools_list_pagination(self) -> None:
        srv = self._make_server(max_tools_list_bytes=6000)
        collected: list[str] = []
        cursor = ""
        pages = 0
        while True:
            pages += 1
            params = {"cursor": cursor} if cursor else {}
            resp = await srv.handle_message(
                {"jsonrpc": "2.0", "id": pages, "method": "tools/list", "params": params}
            )
            assert resp is not None
            self.assertLessEqual(len(json.dumps(resp).encode("utf-8")), 6000)
            for item in resp["result"]["tools"]:
                collected.append(item["name"])
            cursor = resp["result"].get("nextCursor", "")
            if not cursor:
                break
            self.assertLess(pages, 30)
        self.assertGreater(pages, 1)
        self.assertEqual(collected, [t.name for t in srv.tools])

    async def test_safe_tool_calls(self) -> None:
        srv = self._make_server(enabled_namespaces=["desktop", "volume", "dev"])
        sys_resp = await srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "desktop.system_info", "arguments": {}},
            }
        )
        assert sys_resp is not None
        self.assertFalse(sys_resp["result"]["isError"])
        self.assertTrue(sys_resp["result"]["content"][0]["text"])

        vol_resp = await srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "self.audio_speaker.get_volume_status", "arguments": {}},
            }
        )
        assert vol_resp is not None
        self.assertFalse(vol_resp["result"]["isError"])
        payload = json.loads(vol_resp["result"]["content"][0]["text"])
        self.assertIn("available", payload)

        missing = await srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "dev.nonexistent", "arguments": {}},
            }
        )
        assert missing is not None
        self.assertIn("error", missing)

    def test_mask_endpoint_url(self) -> None:
        masked = mask_endpoint_url("wss://api.xiaozhi.me/mcp/?token=supersecret123&mode=pc")
        self.assertNotIn("supersecret123", masked)
        self.assertIn("token=%2A%2A%2A", masked)
        self.assertIn("mode=pc", masked)

    async def test_websocket_bridge_roundtrip(self) -> None:
        srv = self._make_server(enabled_namespaces=["desktop", "volume"])
        received: dict[int, dict] = {}
        done = asyncio.Event()

        async def _mock_xiaozhi_cloud(ws) -> None:
            for req in (
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "desktop.system_info", "arguments": {}},
                },
            ):
                await ws.send(json.dumps(req))
                reply = json.loads(await ws.recv())
                received[reply["id"]] = reply
            done.set()

        async with websockets.serve(_mock_xiaozhi_cloud, "127.0.0.1", 0) as ws_server:
            port = ws_server.sockets[0].getsockname()[1]
            bridge_task = asyncio.create_task(
                run_websocket_bridge(srv, f"ws://127.0.0.1:{port}/mcp/?token=testtok")
            )
            try:
                await asyncio.wait_for(done.wait(), timeout=5.0)
            finally:
                bridge_task.cancel()
                try:
                    await bridge_task
                except asyncio.CancelledError:
                    pass

        self.assertEqual(len(received), 4)
        self.assertEqual(received[1]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(received[2]["result"], {})
        self.assertEqual(len(received[3]["result"]["tools"]), 22)
        self.assertFalse(received[4]["result"]["isError"])

    def test_validate_endpoint_url(self) -> None:
        self.assertFalse(validate_endpoint_url("")[0])
        self.assertFalse(validate_endpoint_url("https://api.xiaozhi.me/mcp/")[0])
        self.assertFalse(validate_endpoint_url("wss://")[0])
        self.assertFalse(validate_endpoint_url("wss://api.xiaozhi.me/mcp/?token=a b")[0])
        self.assertTrue(validate_endpoint_url("wss://api.xiaozhi.me/mcp/?token=abc")[0])
        self.assertTrue(validate_endpoint_url("ws://127.0.0.1:8765/mcp")[0])

    async def test_fail_fast_invalid_url_emits_error(self) -> None:
        srv = self._make_server(enabled_namespaces=["volume"])
        events: list[tuple[str, str]] = []
        await run_websocket_bridge(
            srv,
            "not-a-ws-url",
            fail_fast_initial=True,
            on_status=lambda st, msg: events.append((st, msg)),
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], "error")

    async def test_fail_fast_http_401_rejected(self) -> None:
        srv = self._make_server(enabled_namespaces=["volume"])
        events: list[tuple[str, str]] = []

        def _reject_401(_conn, _req):
            return Response(401, "Unauthorized", websockets.Headers(), b"bad token")

        async def _noop(_ws):
            pass

        async with websockets.serve(_noop, "127.0.0.1", 0, process_request=_reject_401) as ws_server:
            port = ws_server.sockets[0].getsockname()[1]
            await run_websocket_bridge(
                srv,
                f"ws://127.0.0.1:{port}/mcp/?token=wrong",
                fail_fast_initial=True,
                on_status=lambda st, msg: events.append((st, msg)),
            )
        self.assertEqual(events[0][0], "connecting")
        self.assertEqual(events[-1][0], "error")
        self.assertIn("401", events[-1][1])
        self.assertIn("masukkan ulang", events[-1][1].lower())

    async def test_fail_fast_immediate_close_detected(self) -> None:
        srv = self._make_server(enabled_namespaces=["volume"])
        events: list[tuple[str, str]] = []

        async def _kick_immediately(ws):
            await ws.close(code=1008, reason="Invalid token")

        async with websockets.serve(_kick_immediately, "127.0.0.1", 0) as ws_server:
            port = ws_server.sockets[0].getsockname()[1]
            await run_websocket_bridge(
                srv,
                f"ws://127.0.0.1:{port}/mcp/?token=bad",
                fail_fast_initial=True,
                verify_settle_seconds=0.4,
                on_status=lambda st, msg: events.append((st, msg)),
            )
        self.assertEqual(events[0][0], "connecting")
        self.assertEqual(events[-1][0], "error")
        self.assertIn("masukkan ulang", events[-1][1].lower())

    async def test_gui_connect_failure_and_verified_success(self) -> None:
        import tkinter as tk
        from src.ui.gui_app import XiaoVoxGuiApp

        srv = self._make_server(enabled_namespaces=["desktop", "volume"])
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg = {"mcp_endpoint": "", "auto_connect": False, "enabled_namespaces": ["desktop", "volume"]}
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            app = XiaoVoxGuiApp(
                config_path=cfg_path,
                config=cfg,
                server=srv,
                initial_endpoint="",
            )
            try:
                app.root.withdraw()

                # 1) Invalid URL -> error state, NOT saved
                app.endpoint_var.set("http://wrong")
                app.connect_now()
                for _ in range(40):
                    app.root.update()
                    if app._current_state == "error":
                        break
                    await asyncio.sleep(0.05)
                self.assertEqual(app._current_state, "error")
                self.assertEqual(app.prompt_card.winfo_manager(), "")
                self.assertIn("masukkan ulang", app.status_title.cget("text").lower())
                self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8"))["mcp_endpoint"], "")

                # 2) Valid mock WS server -> verified connected, checkmark state, SAVED
                async def _ok_server(ws):
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}))
                    await ws.recv()
                    await asyncio.sleep(0.5)

                async with websockets.serve(_ok_server, "127.0.0.1", 0) as ws_server:
                    port = ws_server.sockets[0].getsockname()[1]
                    good_url = f"ws://127.0.0.1:{port}/mcp/?token=ok123"
                    app.endpoint_var.set(good_url)
                    app.connect_now()
                    for _ in range(60):
                        app.root.update()
                        if app._current_state == "connected" and "ESP32" in app._handshake_text:
                            break
                        await asyncio.sleep(0.05)
                    self.assertEqual(app._current_state, "connected")
                    self.assertEqual(app.prompt_card.winfo_manager(), "pack")
                    shown_prompt = app.prompt_text_box.get("1.0", "end-1c")
                    self.assertIn("memory.get_recent", shown_prompt)
                    self.assertIn("skills.save", shown_prompt)
                    self.assertIn("xiaozhi.me", app.prompt_guide_label.cget("text").lower())
                    self.assertIn("configure", app.prompt_guide_label.cget("text").lower())
                    app.copy_prompt_to_clipboard()
                    self.assertEqual(app.root.clipboard_get(), shown_prompt)
                    self.assertEqual(
                        json.loads(cfg_path.read_text(encoding="utf-8"))["mcp_endpoint"],
                        good_url,
                    )
                    self.assertEqual(app.indicator._state, "connected")
                    app.disconnect_now()
                    app.root.update()
                    self.assertEqual(app.prompt_card.winfo_manager(), "")
            except tk.TclError as exc:
                self.skipTest(f"No GUI display available: {exc}")
            finally:
                import gc
                app._on_close()
                del app
                gc.collect()

    def test_stdio_bridge_roundtrip(self) -> None:
        msgs = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}),
            ]
        ) + "\n"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "main.py"), "--config", str(ROOT / "config.example.json"), "--stdio"],
            input=msgs,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "xiaodesk")
        self.assertEqual(lines[1]["result"], {})
        self.assertEqual(len(lines[2]["result"]["tools"]), 99)


if __name__ == "__main__":
    unittest.main()
