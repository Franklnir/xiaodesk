"""Multi-scenario tests for Obsidian memory vault, habit profiling, skill reliability, and anti-repeat learning."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.mcp.mcp_server import McpServer
from src.mcp.tooling import McpTool, Property, PropertyList, PropertyType
from src.mcp.tools.memory.service import MemoryVaultService, redact_secrets
from src.mcp.tools.skills.service import SkillMemoryService


class TestMemoryVaultAndHermioneLearning(unittest.IsolatedAsyncioTestCase):
    async def test_scenario_1_obsidian_vault_structure_and_session_recall(self) -> None:
        """Scenario: Yesterday's session + notes + timestamped daily log -> one-call memory.get_recent."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            vault_dir = root / "vault"
            log_dir = root / "logs"
            skill_mem = SkillMemoryService(store_path=root / "skills.json")
            mem = MemoryVaultService(vault_dir=vault_dir, log_dir=log_dir, skill_memory=skill_mem)

            # Verify initial Obsidian folders & _INDEX.md created.
            for sub in ("daily", "sessions", "browser", "profile", "lessons", "notes"):
                self.assertTrue((vault_dir / sub).is_dir())
            self.assertTrue((vault_dir / "_INDEX.md").is_file())

            # Save a session summary with next_steps & secrets (must be redacted!).
            saved = await mem.save_note(
                "Diskusi Laporan Skripsi",
                "Sudah selesai bab 2. Jangan simpan token=supersecret999 atau password=rahasia.",
                folder="sessions",
                tags="skripsi, kuliah",
                next_steps="Lanjut revisi bab 3 dan buka SIMBA",
            )
            self.assertEqual(saved["status"], "success")
            self.assertTrue(saved["obsidian_link"].startswith("[[sessions/"))
            note_path = vault_dir / saved["path"]
            note_text = note_path.read_text(encoding="utf-8")
            self.assertIn("title: \"Diskusi Laporan Skripsi\"", note_text)
            self.assertIn("tags: [xiaozhi, sessions, skripsi, kuliah]", note_text)
            self.assertIn("next_steps:", note_text)
            self.assertNotIn("supersecret999", note_text)
            self.assertNotIn("rahasia", note_text)
            self.assertIn("token=***", note_text)
            self.assertIn("password=***", note_text)

            # Append an update to the same note.
            updated = await mem.save_note(
                "Diskusi Laporan Skripsi",
                "Tambahan: grafik metodologi sudah disetujui dosen.",
                folder="sessions",
                append=True,
            )
            self.assertEqual(updated["status"], "success")
            updated_text = (vault_dir / updated["path"]).read_text(encoding="utf-8")
            self.assertIn("Tambahan: grafik metodologi sudah disetujui dosen.", updated_text)
            self.assertIn("Lanjut revisi bab 3", updated_text)

            # Record a website, app, and file event.
            mem.record_tool_event(
                "ego.open",
                {"url": "https://simba.kampus.ac.id/?token=xyz123"},
                success=True,
                duration_ms=800,
                summary="url=https://simba.kampus.ac.id/?token=xyz123",
                parsed_result={"url": "https://simba.kampus.ac.id/?token=xyz123", "title": "SIMBA Kampus"},
            )
            mem.record_tool_event(
                "self.application.launch",
                {"app_name": "VS Code"},
                success=True,
                duration_ms=420,
                summary="app_name=VS Code",
            )
            mem.record_tool_event(
                "dev.edit_file",
                {"path": "D:/Skripsi/bab3.md"},
                success=True,
                duration_ms=35,
                summary="path=D:/Skripsi/bab3.md",
            )

            # One-call briefing!
            brief = await mem.get_recent(days=2)
            self.assertEqual(brief["status"], "success")
            self.assertRegex(brief["now"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
            self.assertEqual(brief["recent_notes"][0]["title"], "Diskusi Laporan Skripsi")
            self.assertIn("bab 3", brief["recent_notes"][0]["next_steps"].lower())
            self.assertEqual(brief["recent_websites"][0]["label"], "SIMBA Kampus")
            self.assertNotIn("xyz123", json.dumps(brief))
            self.assertEqual(brief["top_apps"][0]["label"], "VS Code")
            self.assertEqual(brief["top_files"][0]["label"], "bab3.md")
            self.assertIn("SIMBA", brief["daily_tail"])

            # Check generated Obsidian Markdown files.
            self.assertIn("SIMBA Kampus", (vault_dir / "browser" / "recent.md").read_text(encoding="utf-8"))
            self.assertNotIn("xyz123", (vault_dir / "browser" / "recent.md").read_text(encoding="utf-8"))
            habits_md = (vault_dir / "profile" / "HABITS.md").read_text(encoding="utf-8")
            self.assertIn("VS Code", habits_md)
            self.assertIn("SIMBA Kampus", habits_md)
            self.assertIn("bab3.md", habits_md)
            index_md = (vault_dir / "_INDEX.md").read_text(encoding="utf-8")
            self.assertIn("[[profile/HABITS]]", index_md)
            self.assertIn("[[browser/recent]]", index_md)

    async def test_scenario_2_hermione_anti_repeat_and_recovery(self) -> None:
        """Scenario: Same failing tool call repeated >=2x triggers warning, then recovery logs lesson."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            vault_dir = root / "vault"
            srv = McpServer(
                {
                    "enabled_namespaces": ["memory", "skills"],
                    "vault_path": str(vault_dir),
                    "log_dir": str(root / "logs"),
                    "output_dir": str(root / "output"),
                    "allow_session_guard_hint": False,
                }
            )
            srv.register_tools()

            attempts = {"n": 0}

            async def _flaky_click(args: dict) -> str:
                attempts["n"] += 1
                if attempts["n"] <= 3:
                    return json.dumps({"status": "error", "message": f"Selector gagal: {args['target']}"})
                return json.dumps({"status": "success", "clicked": args["target"]})

            srv.tools.append(
                McpTool(
                    "ego.mock_click",
                    "Mock click tool for failure learning test",
                    PropertyList([Property("target", PropertyType.STRING)]),
                    _flaky_click,
                )
            )

            async def _call(target: str) -> dict:
                resp = await srv.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": attempts["n"] + 1,
                        "method": "tools/call",
                        "params": {"name": "ego.mock_click", "arguments": {"target": target}},
                    }
                )
                assert resp is not None
                return resp["result"]

            # 1st fail -> no nagging warning yet.
            r1 = await _call("text=Simpan")
            self.assertEqual(len(r1["content"]), 1)

            # 2nd identical fail -> Auto-Learn Warning injected!
            r2 = await _call("text=Simpan")
            self.assertGreaterEqual(len(r2["content"]), 2)
            self.assertIn("Auto-Learn Warning", r2["content"][-1]["text"])
            self.assertIn("2 kali", r2["content"][-1]["text"])
            self.assertIn("JANGAN ulangi", r2["content"][-1]["text"])

            # 3rd identical fail -> escalates to 3 kali!
            r3 = await _call("text=Simpan")
            self.assertIn("3 kali", r3["content"][-1]["text"])

            # memory.get_recent surfaces it under avoid_patterns!
            brief_raw = await srv.handle_message(
                {"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "memory.get_recent", "arguments": {}}}
            )
            assert brief_raw is not None
            brief = json.loads(brief_raw["result"]["content"][0]["text"])
            self.assertTrue(brief["avoid_patterns"])
            self.assertEqual(brief["avoid_patterns"][0]["consecutive_fails"], 3)

            # 4th call succeeds -> recovery logged to AUTO_LESSONS.md!
            r4 = await _call("text=Simpan")
            self.assertEqual(len(r4["content"]), 1)
            lessons_md = (vault_dir / "lessons" / "AUTO_LESSONS.md").read_text(encoding="utf-8")
            self.assertIn("Jangan Diulang", lessons_md)
            self.assertIn("Sempat Gagal lalu Berhasil", lessons_md)
            self.assertIn("pulih 1x", lessons_md)

    async def test_scenario_3_skill_reliability_ranking_and_failed_approaches(self) -> None:
        """Scenario: Reliable skill ranks above failing skill, use_count auto-increments, failed_approaches preserved."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            store = root / "skills.json"
            svc = SkillMemoryService(store_path=store, ego_user_data_dir=root / "no_ego")

            await svc.save_skill(
                "SIMBA Lama",
                "Alur lama login SIMBA",
                aliases="simba, simbar",
                target_or_url="https://old-simba.example.com",
                failed_approaches="Klik text=Masuk sering gagal karena popup",
                outcome="fail",
                error_note="Timeout menunggu tombol",
            )
            await svc.save_skill(
                "SIMBA Lama",
                "Alur lama login SIMBA",
                outcome="fail",
                failed_approaches="Pakai desktop.scroll di iframe",
            )

            await svc.save_skill(
                "SIMBA Baru",
                "Alur baru stabil SIMBA",
                aliases="simba, simbar",
                target_or_url="https://new-simba.example.com",
                steps="1. ego.open 2. ego.inspect_dom 3. klik css=#btn-login",
                outcome="success",
            )
            await svc.save_skill("SIMBA Baru", "Alur baru stabil SIMBA", outcome="success")
            await svc.save_skill("SIMBA Baru", "Alur baru stabil SIMBA", outcome="success")

            # get_skill increments use_count & sets timestamp.
            got = await svc.get_skill("SIMBA Baru")
            self.assertEqual(got["skill"]["use_count"], 1)
            self.assertEqual(got["skill"]["success_count"], 3)
            self.assertEqual(got["skill"]["success_rate_pct"], 100.0)
            self.assertRegex(got["skill"]["last_used_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

            # find_references ranks reliable SIMBA Baru above failing SIMBA Lama!
            found = await svc.find_references("simbar")
            self.assertEqual(found["skills"][0]["name"], "SIMBA Baru")
            self.assertEqual(found["best_website"]["url"], "https://new-simba.example.com")
            old_skill = next(s for s in found["skills"] if s["name"] == "SIMBA Lama")
            self.assertEqual(old_skill["fail_count"], 2)
            self.assertEqual(old_skill["success_rate_pct"], 0.0)
            self.assertIn("Klik text=Masuk sering gagal karena popup", old_skill["failed_approaches"])
            self.assertIn("Pakai desktop.scroll di iframe", old_skill["failed_approaches"])

    async def test_scenario_4_search_pagination_delete_and_path_security(self) -> None:
        """Scenario: Search vault + JSONL logs, paginate long note, delete cleanly, block traversal."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            vault_dir = root / "vault"
            log_dir = root / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "tool_calls.jsonl").write_text(
                json.dumps(
                    {
                        "ts": "2026-12-27 19:00:00",
                        "tool": "ego.open",
                        "status": "success",
                        "duration_ms": 500,
                        "error": "",
                        "summary": "url=https://edlink.id, project=metodologi",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            mem = MemoryVaultService(vault_dir=vault_dir, log_dir=log_dir)
            long_body = "\n".join(f"Baris {i}: pembahasan arsitektur mikrokontroler ESP32." for i in range(1, 120))
            saved = await mem.save_note("Catatan Panjang ESP32", long_body, folder="notes", tags="esp32, iot")

            # Search finds both vault note & tool_calls.jsonl audit summary.
            s1 = await mem.search("esp32")
            self.assertEqual(s1["notes"][0]["title"], "Catatan Panjang ESP32")
            s2 = await mem.search("edlink")
            self.assertEqual(len(s2["tool_log_hits"]), 1)

            # Read pagination.
            p1 = await mem.read_note(saved["path"], offset=0, max_chars=900)
            self.assertTrue(p1["has_more"])
            p2 = await mem.read_note(saved["path"], offset=p1["next_offset"], max_chars=900)
            self.assertIn("Baris", p2["content"])
            self.assertNotEqual(p1["content"], p2["content"])

            # Path traversal blocked!
            with self.assertRaises(ValueError):
                await mem.read_note("../../config.json")
            with self.assertRaises(ValueError):
                await mem.delete_note("../../config.json")
            with self.assertRaises(ValueError):
                await mem.read_note(".state/learning_stats.json")
            with self.assertRaises(ValueError):
                await mem.save_note("Bad", "x", folder="../evil")

            # _INDEX.md protected from deletion.
            idx_del = await mem.delete_note("_INDEX.md")
            self.assertEqual(idx_del["status"], "error")

            # Valid delete works cleanly.
            ok_del = await mem.delete_note(saved["path"])
            self.assertEqual(ok_del["status"], "success")
            self.assertFalse((vault_dir / saved["path"]).exists())

    def test_scenario_5_redact_secrets_helper(self) -> None:
        raw = "wss://api.xiaozhi.me/mcp/?token=abc123&key=k999 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9 password=mypass"
        safe = redact_secrets(raw)
        for leaked in ("abc123", "k999", "eyJhbGciOiJIUzI1NiJ9", "mypass"):
            self.assertNotIn(leaked, safe)


if __name__ == "__main__":
    unittest.main()
