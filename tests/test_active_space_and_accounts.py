"""Tests for Ego Lite active-space tracking (preview follows active agent space) and Google account registry."""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from src.desktop_app.api_server import DesktopAppState, start_desktop_api
from src.mcp.tools.ego.service import EgoBrowserService
from src.utils.google_accounts import (
    account_space_name,
    delete_account,
    find_account,
    import_profiles_to_registry,
    load_accounts,
    sync_profiles_into_registry,
    upsert_account,
)


def _write_png(path: Path) -> None:
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes)


class TestGoogleAccountRegistry(unittest.TestCase):
    def test_crud_resolve_and_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "Output"
            output_dir.mkdir()

            first = upsert_account(output_dir, label="Kuliah", email="Kuliah@Gmail.com", ego_profile_id="Profile 7")
            self.assertTrue(first["is_default"])  # first account becomes default automatically
            self.assertEqual(first["email"], "kuliah@gmail.com")

            second = upsert_account(output_dir, label="Pribadi", email="pribadi@gmail.com", ego_profile_id="Profile 9", is_default=True)
            accounts = load_accounts(output_dir)
            self.assertEqual(len(accounts), 2)
            self.assertEqual([a["email"] for a in accounts if a["is_default"]], ["pribadi@gmail.com"])
            self.assertTrue(accounts[0]["is_default"])  # default sorted first => pribadi is index 0
            self.assertEqual(accounts[0]["email"], "pribadi@gmail.com")
            self.assertEqual(accounts[1]["is_default"], False)
            self.assertEqual(second["label"], "Pribadi")

            self.assertEqual(find_account(output_dir, "kuliah")["email"], "kuliah@gmail.com")
            self.assertEqual(find_account(output_dir, "PROFILE 9")["email"], "pribadi@gmail.com")
            self.assertEqual(find_account(output_dir, "pribadi@gmail.com")["acc_id"], second["acc_id"])
            self.assertIsNone(find_account(output_dir, "tidak-ada"))

            updated = upsert_account(output_dir, acc_id=first["acc_id"], label="Kuliah 2026", email="kuliah@gmail.com", ego_profile_id="Profile 10")
            self.assertEqual(updated["label"], "Kuliah 2026")
            self.assertEqual(updated["ego_profile_id"], "Profile 10")

            self.assertTrue(delete_account(output_dir, second["acc_id"]))
            remaining = load_accounts(output_dir)
            self.assertEqual(len(remaining), 1)
            self.assertTrue(remaining[0]["is_default"])  # default moved to remaining account
            self.assertFalse(delete_account(output_dir, "acc_missing"))

    def test_sync_and_import_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "Output"
            output_dir.mkdir()
            upsert_account(output_dir, label="Kuliah", email="kuliah@gmail.com")

            profiles = [
                {"id": "Profile 7", "name": "Profile 7", "email": "kuliah@gmail.com"},
                {"id": "Profile 9", "name": "Pribadi", "email": "pribadi@gmail.com"},
            ]
            accounts = sync_profiles_into_registry(output_dir, profiles)
            self.assertEqual(accounts[0]["ego_profile_id"], "Profile 7")

            created = import_profiles_to_registry(output_dir, profiles)
            self.assertEqual(created, 1)  # pribadi added, kuliah already registered
            emails = sorted(a["email"] for a in load_accounts(output_dir))
            self.assertEqual(emails, ["kuliah@gmail.com", "pribadi@gmail.com"])

    def test_space_name(self) -> None:
        self.assertEqual(account_space_name("Kuliah.Saya+1@gmail.com"), "xiaodesk-acc-kuliah-saya-1")


class _ScriptCapturingEgo(EgoBrowserService):
    """EgoBrowserService whose Ego Node runtime is replaced by a deterministic stub."""

    def __init__(self, output_dir: Path) -> None:
        super().__init__(output_dir=output_dir)
        self.scripts: list[str] = []

    async def _run_mjs(self, script_body: str, *, timeout: int = 45) -> dict:
        import re

        self.scripts.append(script_body)
        if "display_label" in script_body and "listTaskSpaces" in script_body:
            return {
                "status": "success",
                "count": 2,
                "spaces": [
                    {"id": 1, "name": "space-a", "ownership": "agent", "recentTabTitles": []},
                    {"id": 2, "name": "space-b", "ownership": "agent", "recentTabTitles": []},
                ],
            }
        if "const spName = " in script_body and "const reqProfileId = " in script_body:
            sp = re.search(r"const spName = (\"[^\"]*\")", script_body)
            sp_name = json.loads(sp.group(1)) if sp else "unknown-space"
            pid = re.search(r"const reqProfileId = (\"[^\"]*\")", script_body)
            pid_val = json.loads(pid.group(1)) if pid else ""
            return {
                "status": "success",
                "space": sp_name,
                "space_id": 2,
                "profile_id": pid_val,
                "page_label": "p1",
                "url": "https://example.com/",
                "title": "Example Domain",
                "reused_existing": False,
                "snapshot": "[p1 \"Example Domain\"]\nroot\n  heading \"Example Domain\"",
            }
        if "entry.ownership" in script_body and "const task = await _activateEntry(entry)" in script_body:
            sp = re.search(r"_resolveSpaceEntry\(spaces, (\"[^\"]*\")\)", script_body)
            sp_name = json.loads(sp.group(1)) if sp else "unknown-space"
            return {
                "status": "success",
                "space": sp_name,
                "space_id": 2,
                "ownership": "agent",
                "page_label": "p1",
                "url": "https://example.com/",
                "title": "Example Domain",
                "tab_count": 1,
                "tabs": [],
                "snapshot": "",
            }
        return {"status": "success", "spaces": []}


class TestActiveSpaceTracking(unittest.TestCase):
    def test_record_and_annotate_active_space(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "Output"
            output_dir.mkdir()
            svc = _ScriptCapturingEgo(output_dir)

            res = asyncio.run(svc.focus_space("space-b", snapshot=False, bring_to_front=False))
            self.assertEqual(res["status"], "success")
            active = svc.read_active_space()
            self.assertIsNotNone(active)
            self.assertEqual(active["space"], "space-b")
            self.assertEqual(active["action"], "focus_space")
            self.assertTrue(svc._is_active_space_fresh(active))
            self.assertTrue((output_dir.parent / "Data" / "active_space.json").is_file())

            spaces_res = asyncio.run(svc.list_spaces())
            by_name = {s["name"]: s for s in spaces_res["spaces"]}
            self.assertTrue(by_name["space-b"]["is_active"])
            self.assertFalse(by_name["space-a"]["is_active"])
            self.assertEqual(spaces_res["active_space"]["space"], "space-b")
            self.assertTrue(spaces_res["active_space"]["is_active"])

    def test_stale_active_space_is_not_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "Output"
            output_dir.mkdir()
            svc = _ScriptCapturingEgo(output_dir)
            active_file = output_dir.parent / "Data" / "active_space.json"
            active_file.parent.mkdir(parents=True, exist_ok=True)
            active_file.write_text(
                json.dumps({"space": "space-b", "action": "snapshot", "ts": time.time() - 3600}),
                encoding="utf-8",
            )
            spaces_res = asyncio.run(svc.list_spaces())
            self.assertFalse(any(s.get("is_active") for s in spaces_res["spaces"]))
            self.assertFalse(spaces_res["active_space"]["is_active"])


class TestOpenWithRegisteredAccount(unittest.TestCase):
    def test_open_uses_account_profile_and_dedicated_space(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "Output"
            output_dir.mkdir()
            upsert_account(output_dir, label="Kuliah", email="kuliah@gmail.com", ego_profile_id="Profile 7")
            svc = _ScriptCapturingEgo(output_dir)

            res = asyncio.run(
                svc.open_url(
                    "https://example.com/",
                    account="Kuliah",
                    bring_to_front=False,
                    reuse_existing=False,
                )
            )
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["space"], "xiaodesk-acc-kuliah")
            self.assertEqual(res["profile_id"], "Profile 7")
            self.assertEqual(res["account"]["email"], "kuliah@gmail.com")
            joined = "\n".join(svc.scripts)
            self.assertIn('const spName = "xiaodesk-acc-kuliah"', joined)
            self.assertIn('const reqProfileId = "Profile 7"', joined)
            active = svc.read_active_space()
            self.assertEqual(active["space"], "xiaodesk-acc-kuliah")
            self.assertEqual(active["account_email"], "kuliah@gmail.com")

            missing = asyncio.run(svc.open_url("https://example.com/", account="Tidak Ada"))
            self.assertEqual(missing["status"], "error")
            self.assertIn("belum terdaftar", missing["message"])

    def test_open_account_without_profile_id_refreshes_from_live_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "Output"
            output_dir.mkdir()
            upsert_account(output_dir, label="Pribadi", email="pribadi@gmail.com")

            class _ProfileEgo(_ScriptCapturingEgo):
                async def list_profiles(self) -> dict:  # type: ignore[override]
                    return {
                        "status": "success",
                        "profiles": [{"id": "Profile 9", "name": "Profile 9", "email": "pribadi@gmail.com"}],
                        "chrome_profiles": [],
                    }

            svc = _ProfileEgo(output_dir)
            res = asyncio.run(svc.open_url("https://example.com/", account="Pribadi", bring_to_front=False, reuse_existing=False))
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["profile_id"], "Profile 9")
            self.assertEqual(load_accounts(output_dir)[0]["ego_profile_id"], "Profile 9")


class _PreviewEgo:
    """Fake Ego service for DesktopAppState preview tests."""

    def __init__(self, *, active_info: dict | None, spaces: list[dict], output_dir: Path) -> None:
        self.active_info = active_info
        self.spaces = spaces
        self.output_dir = output_dir
        self.screenshot_calls: list[dict] = []

    def read_active_space(self) -> dict | None:
        return self.active_info

    async def list_spaces(self) -> dict:
        return {"status": "success", "spaces": self.spaces, "active_space": self.active_info}

    async def list_profiles(self) -> dict:
        return {
            "status": "success",
            "profiles": [{"id": "Profile 7", "name": "Profile 7", "email": "kuliah@gmail.com"}],
            "chrome_profiles": [],
        }

    async def screenshot(self, *, space="xiaovox", page_label="p1", filename="", full_page=False) -> dict:
        self.screenshot_calls.append({"space": space, "page_label": page_label, "filename": filename})
        out = self.output_dir / "Screenshots" / (filename or "shot.png")
        _write_png(out)
        resolved_space = space
        return {
            "status": "success",
            "space": resolved_space,
            "page_label": page_label,
            "url": "https://example.com/",
            "title": "Example Domain",
            "path": str(out),
        }


class TestPreviewAndAccountsAPI(unittest.TestCase):
    def _req(self, base: str, token: str, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
        req.add_header("X-XiaoDesk-Token", token)
        req.add_header("Origin", base.rstrip("/"))
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), json.loads(exc.read().decode("utf-8"))

    def test_preview_auto_follows_active_space_and_accounts_crud(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {
                "mcp_endpoint": "",
                "home_dir": str(root / "Hub"),
                "enabled_namespaces": ["desktop", "ego", "xiaodesk", "automation", "dev"],
            }
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            state = DesktopAppState(cfg_path, config=cfg, auto_start_bridge=False)
            active_info = {
                "space": "space-b",
                "page_label": "p2",
                "action": "act",
                "title": "Tab B",
                "url": "https://example.com/b",
                "updated_at": "2026-12-29 10:00:00",
                "ts": time.time(),
            }
            fake_ego = _PreviewEgo(
                active_info=active_info,
                spaces=[
                    {"id": 1, "name": "space-a", "ownership": "agent", "index": 1, "is_active": False},
                    {"id": 2, "name": "space-b", "ownership": "agent", "index": 2, "is_active": True},
                ],
                output_dir=state.hub["output"],
            )
            state.ego = fake_ego
            state.runner._ego = fake_ego
            httpd, base = start_desktop_api(state, port=0)
            tok = state.session_token
            try:
                with patch("src.desktop_app.api_server.find_ego_binary", return_value="ego.exe"):
                    code, _, data = self._req(base, tok, "GET", "/api/ego/preview?space=auto")
                    self.assertEqual(code, 200)
                    self.assertEqual(data["status"], "success")
                    self.assertEqual(data["space"], "space-b")
                    self.assertTrue(data["active"])
                    self.assertEqual(data["active_space"]["space"], "space-b")
                    self.assertEqual(fake_ego.screenshot_calls[-1]["space"], "space-b")
                    self.assertEqual(fake_ego.screenshot_calls[-1]["page_label"], "p2")

                    # stale active info -> fallback to spaces list is_active heuristic
                    fake_ego.active_info = {**active_info, "ts": time.time() - 7200}
                    code, _, data = self._req(base, tok, "GET", "/api/ego/preview?space=auto")
                    self.assertEqual(code, 200)
                    self.assertEqual(data["space"], "space-b")
                    self.assertFalse(data["active"])

                # Accounts registry API CRUD
                code, _, data = self._req(base, tok, "GET", "/api/accounts")
                self.assertEqual(code, 200)
                self.assertEqual(data["count"], 0)

                code, _, data = self._req(
                    base, tok, "POST", "/api/accounts",
                    {"label": "Kuliah", "email": "kuliah@gmail.com", "ego_profile_id": "Profile 7", "is_default": True},
                )
                self.assertEqual(code, 200)
                acc_id = data["account"]["acc_id"]
                self.assertEqual(data["account"]["label"], "Kuliah")

                code, _, data = self._req(base, tok, "GET", "/api/accounts")
                self.assertEqual(data["count"], 1)
                self.assertEqual(data["default_account"]["email"], "kuliah@gmail.com")

                with patch("src.desktop_app.api_server.find_ego_binary", return_value="ego.exe"):
                    code, _, data = self._req(base, tok, "POST", "/api/accounts/import-profiles", {})
                    self.assertEqual(code, 200)
                    self.assertEqual(data["created"], 0)  # kuliah already registered

                code, _, data = self._req(base, tok, "DELETE", f"/api/accounts/{acc_id}")
                self.assertEqual(code, 200)
                code, _, data = self._req(base, tok, "GET", "/api/accounts")
                self.assertEqual(data["count"], 0)
            finally:
                httpd.shutdown()
                state.shutdown()


if __name__ == "__main__":
    unittest.main()
