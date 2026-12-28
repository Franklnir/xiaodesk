"""Unit and live Ego Lite integration tests for ego.inspect_dom and snapshot pagination."""

from __future__ import annotations

import functools
import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.mcp.mcp_server import McpServer
from src.mcp.tools.ego.service import (
    _build_inspect_dom_js,
    _compact_snapshot_paged,
)
from src.utils.platform_support import find_ego_binary

_MAIN_HTML = """<!doctype html>
<html lang="id">
<head>
  <meta charset="utf-8" />
  <title>Uji DOM Inspector</title>
  <style>
    body { font-family: sans-serif; margin: 16px; }
    .icon-btn { width: 28px; height: 28px; padding: 2px; border: 1px solid #999; background: #eee; }
    .pointer-chip { display: inline-block; padding: 4px 10px; background: #dbeafe; cursor: pointer; }
    .hidden-btn { display: none; }
    .dense-grid { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 24px; }
    .spacer { height: 900px; }
  </style>
</head>
<body>
  <h1>Halaman Uji Tombol Kecil</h1>
  <div id="status">BELUM_DIKLIK</div>

  <div id="toolbar">
    <button class="icon-btn" aria-label="Hapus item" data-testid="btn-delete" onclick="document.getElementById('status').textContent='HAPUS_TERKLIK'">
      <svg viewBox="0 0 24 24" width="16" height="16"><path d="M3 6h18"/></svg>
    </button>
    <button class="icon-btn" title="Salin tautan" onclick="document.getElementById('status').textContent='SALIN_TERKLIK'">
      <svg viewBox="0 0 24 24" width="16" height="16"><circle cx="12" cy="12" r="8"/></svg>
    </button>
    <button class="icon-btn" onclick="document.getElementById('status').textContent='GEAR_TERKLIK'">
      <svg class="icon-gear" viewBox="0 0 24 24" width="16" height="16"><rect x="4" y="4" width="16" height="16"/></svg>
    </button>
    <div class="pointer-chip" onclick="document.getElementById('status').textContent='CHIP_TERKLIK'">
      Tombol custom div
    </div>
    <span role="button" tabindex="0" onclick="document.getElementById('status').textContent='SPAN_TERKLIK'">
      Tombol span role
    </span>
    <button class="hidden-btn" id="btn-secret-hidden">Tombol tersembunyi</button>
  </div>

  <form id="login-form">
    <label for="user-email">Email</label>
    <input id="user-email" type="email" value="tes@contoh.id" />
    <label for="user-pass">Password</label>
    <input id="user-pass" type="password" value="rahasia123" />
    <a href="/bantuan">Bantuan</a>
  </form>

  <div id="shadow-host"></div>
  <iframe id="inner-frame" src="/frame.html" width="320" height="80"></iframe>

  <div class="spacer"></div>
  <div class="dense-grid" id="dense-buttons"></div>

  <script>
    const host = document.getElementById('shadow-host');
    const sr = host.attachShadow({ mode: 'open' });
    const sbtn = document.createElement('button');
    sbtn.id = 'shadow-btn';
    sbtn.textContent = 'Aksi Shadow DOM';
    sbtn.onclick = () => { document.getElementById('status').textContent = 'SHADOW_TERKLIK'; };
    sr.appendChild(sbtn);

    const grid = document.getElementById('dense-buttons');
    for (let i = 1; i <= 55; i++) {
      const b = document.createElement('button');
      b.id = 'dense-' + i;
      b.textContent = 'Tombol Padat #' + i;
      b.onclick = () => { document.getElementById('status').textContent = 'DENSE_' + i; };
      grid.appendChild(b);
    }
  </script>
</body>
</html>
"""

_FRAME_HTML = """<!doctype html>
<html lang="id">
<head><meta charset="utf-8" /><title>Inner Frame</title></head>
<body>
  <button id="iframe-btn" onclick="parent.document.getElementById('status').textContent='IFRAME_TERKLIK'">
    Simpan di frame
  </button>
</body>
</html>
"""


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass


class TestEgoDomInspectorUnit(unittest.TestCase):
    def test_snapshot_pagination_preserves_all_lines(self) -> None:
        lines = ["[p1] Dense Page — http://localhost/"] + [
            f'@e{i} button "Tombol nomor {i}"' for i in range(1, 81)
        ]
        raw = "\n".join(lines)

        chunks: list[str] = []
        offset = 0
        pages = 0
        while True:
            pages += 1
            res = _compact_snapshot_paged(raw, max_chars=700, offset=offset)
            body = res["snapshot"].split("\n... [showing chars ")[0]
            chunks.append(body)
            if not res["snapshot_has_more"]:
                break
            next_off = res["snapshot_next_offset"]
            assert next_off is not None and next_off > offset
            offset = next_off
            self.assertLess(pages, 30)

        self.assertGreater(pages, 2)
        combined = "\n".join(chunks)
        self.assertIn('@e1 button "Tombol nomor 1"', combined)
        self.assertIn('@e80 button "Tombol nomor 80"', combined)

        past_end = _compact_snapshot_paged(raw, max_chars=500, offset=999999)
        self.assertEqual(past_end["snapshot"], "")
        self.assertFalse(past_end["snapshot_has_more"])

    def test_build_inspect_dom_js_includes_options(self) -> None:
        js = _build_inspect_dom_js(query="hapus", root_selector="#toolbar", only_visible=False, limit=15)
        self.assertIn('"query": "hapus"', js)
        self.assertIn('"rootSelector": "#toolbar"', js)
        self.assertIn('"onlyVisible": false', js)
        self.assertIn('"limit": 15', js)


class TestEgoDomInspectorLive(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        if not find_ego_binary():
            self.skipTest("Ego Lite (ego-browser) is not installed on this machine.")
        self._tmpdir = tempfile.TemporaryDirectory()
        root = Path(self._tmpdir.name)
        (root / "index.html").write_text(_MAIN_HTML, encoding="utf-8")
        (root / "frame.html").write_text(_FRAME_HTML, encoding="utf-8")
        handler = functools.partial(_QuietHandler, directory=str(root))
        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        self._url = f"http://127.0.0.1:{self._port}/index.html"
        self._space = "xiaovox-dom-test"
        self._srv = McpServer({"enabled_namespaces": ["ego"], "allow_session_guard_hint": False})
        self._srv.register_tools()

    async def asyncTearDown(self) -> None:
        if hasattr(self, "_srv"):
            try:
                await self._call("ego.finish", {"space": self._space, "keep_pages": ""})
            except Exception:
                pass
            try:
                from src.mcp.tools.skills.service import SkillMemoryService

                mem = SkillMemoryService()
                with mem._lock:
                    data = mem._load_store()
                    data["memory"] = [
                        m for m in data["memory"]
                        if not str(m.get("target") or "").startswith(f"http://127.0.0.1:{self._port}")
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

    async def test_inspect_dom_full_coverage_and_click(self) -> None:
        opened = await self._call(
            "ego.open",
            {"url": self._url, "space": self._space, "page_label": "p1"},
        )
        self.assertEqual(opened["status"], "success", msg=str(opened))

        # 1) Paginate through ALL visible interactive elements on the page.
        all_elements: list[dict] = []
        offset = 0
        pages = 0
        first_page: dict = {}
        while True:
            pages += 1
            page = await self._call(
                "ego.inspect_dom",
                {"space": self._space, "offset": offset, "limit": 25},
            )
            self.assertEqual(page["status"], "success", msg=str(page))
            if pages == 1:
                first_page = page
            all_elements.extend(page["elements"])
            if not page["has_more"]:
                break
            self.assertIsNotNone(page["next_offset"])
            self.assertGreater(page["next_offset"], offset)
            offset = page["next_offset"]
            self.assertLess(pages, 10)

        self.assertGreaterEqual(pages, 3)
        self.assertEqual(len(all_elements), first_page["total_found"])
        self.assertGreaterEqual(first_page["shadow_roots_scanned"], 1)
        self.assertGreaterEqual(first_page["same_origin_iframes_scanned"], 1)
        labels = {el["label"] for el in all_elements}
        for i in range(1, 56):
            self.assertIn(f"Tombol Padat #{i}", labels)

        # 2) Tiny SVG icon button with aria-label + actually click it via returned CSS selector!
        hapus = await self._call(
            "ego.inspect_dom",
            {"space": self._space, "query": "Hapus item"},
        )
        self.assertEqual(hapus["total_found"], 1, msg=str(hapus))
        hapus_btn = hapus["elements"][0]
        self.assertTrue(hapus_btn.get("is_icon_only"))
        self.assertTrue(hapus_btn["selector"])

        click_res = await self._call(
            "ego.act",
            {
                "space": self._space,
                "action": "click",
                "target": f"css={hapus_btn['selector']}",
                "snapshot_after": False,
            },
        )
        self.assertEqual(click_res["status"], "success", msg=str(click_res))
        status_eval = await self._call(
            "ego.act",
            {
                "space": self._space,
                "action": "eval",
                "value": "document.getElementById('status').textContent",
                "snapshot_after": False,
            },
        )
        self.assertEqual(status_eval["eval_result"], "HAPUS_TERKLIK")

        # 3) Completely unlabeled SVG icon button (icon class fallback).
        gear = await self._call(
            "ego.inspect_dom",
            {"space": self._space, "query": "icon-gear"},
        )
        self.assertEqual(gear["total_found"], 1, msg=str(gear))
        self.assertIn("icon-gear", gear["elements"][0]["label"])
        self.assertTrue(gear["elements"][0].get("is_icon_only"))

        # 4) Custom JS clickable <div onclick> with cursor:pointer.
        chip = await self._call(
            "ego.inspect_dom",
            {"space": self._space, "query": "Tombol custom div"},
        )
        self.assertGreaterEqual(chip["total_found"], 1, msg=str(chip))
        self.assertEqual(chip["elements"][0]["tag"], "div")

        # 5) Open Shadow DOM button.
        shadow = await self._call(
            "ego.inspect_dom",
            {"space": self._space, "query": "Aksi Shadow DOM"},
        )
        self.assertEqual(shadow["total_found"], 1, msg=str(shadow))
        self.assertTrue(shadow["elements"][0].get("in_shadow"))
        self.assertTrue(shadow["elements"][0].get("shadow_hosts"))

        # 6) Same-origin iframe button.
        iframe_btn = await self._call(
            "ego.inspect_dom",
            {"space": self._space, "query": "Simpan di frame"},
        )
        self.assertEqual(iframe_btn["total_found"], 1, msg=str(iframe_btn))
        self.assertEqual(iframe_btn["elements"][0].get("frame"), "iframe[0]")

        # 7) Hidden button hidden by default, exposed when only_visible=False.
        hidden_default = await self._call(
            "ego.inspect_dom",
            {"space": self._space, "query": "Tombol tersembunyi", "only_visible": True},
        )
        self.assertEqual(hidden_default["total_found"], 0)
        hidden_all = await self._call(
            "ego.inspect_dom",
            {"space": self._space, "query": "Tombol tersembunyi", "only_visible": False},
        )
        self.assertEqual(hidden_all["total_found"], 1, msg=str(hidden_all))
        self.assertIn("hidden", hidden_all["elements"][0].get("states", []))

        # 8) Password value must be masked!
        pw = await self._call(
            "ego.inspect_dom",
            {"space": self._space, "query": "user-pass"},
        )
        self.assertEqual(pw["total_found"], 1, msg=str(pw))
        self.assertEqual(pw["elements"][0].get("value"), "***")
        self.assertNotIn("rahasia123", json.dumps(pw))

        # 9) Scoped root_selector + HTML snippet.
        toolbar = await self._call(
            "ego.inspect_dom",
            {
                "space": self._space,
                "root_selector": "#toolbar",
                "include_html_snippet": True,
            },
        )
        self.assertEqual(toolbar["status"], "success", msg=str(toolbar))
        self.assertIn("<svg", toolbar.get("root_html", ""))
        self.assertTrue(toolbar["elements"][0].get("html", "").startswith("<"))
        self.assertEqual(toolbar["total_found"], 5)

        # 10) Snapshot pagination on full_page.
        snap1 = await self._call(
            "ego.snapshot",
            {"space": self._space, "scope": "full_page", "max_chars": 800, "offset": 0},
        )
        self.assertEqual(snap1["status"], "success", msg=str(snap1))
        self.assertTrue(snap1.get("snapshot_has_more"), msg=str(snap1))
        snap2 = await self._call(
            "ego.snapshot",
            {
                "space": self._space,
                "scope": "full_page",
                "max_chars": 800,
                "offset": snap1["snapshot_next_offset"],
            },
        )
        self.assertEqual(snap2["status"], "success", msg=str(snap2))
        self.assertNotEqual(snap1["snapshot"], snap2["snapshot"])


if __name__ == "__main__":
    unittest.main()
