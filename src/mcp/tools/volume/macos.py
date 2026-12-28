"""macOS volume backend using built-in /usr/bin/osascript (zero extra pip deps)."""

from __future__ import annotations

import shutil
import subprocess

from src.logging import get_logger

logger = get_logger()


class MacosVolumeBackend:
    def __init__(self) -> None:
        self._osascript = shutil.which("osascript") or "/usr/bin/osascript"
        out = self._run_script("output volume of (get volume settings)")
        if out is None:
            raise RuntimeError("Tidak dapat mengakses kontrol volume macOS (osascript).")
        logger.debug("macOS volume backend initialized via %s", self._osascript)

    def _run_script(self, script: str) -> str | None:
        proc = subprocess.run(
            [self._osascript, "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "osascript failed").strip())
        return (proc.stdout or "").strip()

    def get_volume(self) -> int:
        out = self._run_script("output volume of (get volume settings)")
        if not out:
            raise RuntimeError("Unable to read macOS output volume")
        return max(0, min(100, int(out)))

    def set_volume(self, volume: int) -> None:
        val = max(0, min(100, int(volume)))
        self._run_script(f"set volume output volume {val}")
