"""Tests verifying Windows/macOS-only support, Linux removal, and macOS backends."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as app_main
from src.mcp.tools.skills.service import default_ego_user_data_dir
from src.mcp.tools.volume.macos import MacosVolumeBackend
from src.utils import platform_support


class TestWindowsAndMacosOnly(unittest.TestCase):
    def test_linux_modules_removed(self) -> None:
        removed = (
            ROOT / "src/mcp/tools/ego/cdp_bridge.py",
            ROOT / "src/mcp/tools/app/launcher_linux.py",
            ROOT / "src/mcp/tools/app/scanner_linux.py",
            ROOT / "src/mcp/tools/volume/linux.py",
        )
        for path in removed:
            self.assertFalse(path.exists(), msg=f"Linux file should be deleted: {path}")

    def test_platform_support_allows_win_mac_blocks_linux(self) -> None:
        self.assertTrue(platform_support.is_supported_os("win32"))
        self.assertTrue(platform_support.is_supported_os("darwin"))
        self.assertFalse(platform_support.is_supported_os("linux"))

        self.assertEqual(platform_support.get_browser_backend("win32"), "ego_lite")
        self.assertEqual(platform_support.get_browser_backend("darwin"), "ego_lite")
        self.assertEqual(platform_support.get_browser_backend("linux"), "disabled")

        self.assertIsNone(platform_support.find_ego_binary("linux"))
        self.assertIn("Windows dan macOS", platform_support.get_ego_unsupported_reason("linux") or "")

    def test_main_blocks_linux_start_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text('{"mcp_endpoint":"","enabled_namespaces":["volume"]}', encoding="utf-8")
            with (
                mock.patch.object(app_main, "is_supported_os", return_value=False),
                mock.patch("src.ui.gui_app.launch_gui") as mock_gui,
            ):
                rc = app_main.main(["start", "--config", str(cfg_path)])
            self.assertEqual(rc, 2)
            mock_gui.assert_not_called()

    def test_macos_volume_backend_uses_osascript(self) -> None:
        fake_ok = subprocess.CompletedProcess(["osascript"], 0, stdout="45\n", stderr="")
        with (
            mock.patch("src.mcp.tools.volume.macos.shutil.which", return_value="/usr/bin/osascript"),
            mock.patch("src.mcp.tools.volume.macos.subprocess.run", return_value=fake_ok) as mock_run,
        ):
            backend = MacosVolumeBackend()
            self.assertEqual(backend.get_volume(), 45)
            backend.set_volume(120)
            last_cmd = mock_run.call_args.args[0]
            self.assertEqual(last_cmd[-1], "set volume output volume 100")

    def test_macos_ego_user_data_path_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir)
            mac_dir = fake_home / "Library" / "Application Support" / "Citro Labs" / "ego lite" / "User Data"
            mac_dir.mkdir(parents=True, exist_ok=True)
            with (
                mock.patch.dict("os.environ", {"LOCALAPPDATA": ""}, clear=False),
                mock.patch("src.mcp.tools.skills.service.Path.home", return_value=fake_home),
            ):
                self.assertEqual(default_ego_user_data_dir(), mac_dir)

    def test_macos_scripts_exist(self) -> None:
        for script in ("install.sh", "start.sh", "doctor.sh"):
            p = ROOT / script
            self.assertTrue(p.is_file(), msg=f"Missing {script}")
            self.assertTrue(p.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash"))


if __name__ == "__main__":
    unittest.main()
