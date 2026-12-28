"""Volume controller facade for Windows (pycaw) and macOS (osascript)."""

from __future__ import annotations

import platform
import shutil

from src.logging import get_logger

from .backend import VolumeBackend


class VolumeController:
    """Volume controller for Windows and macOS."""

    DEFAULT_VOLUME = 70

    def __init__(self):
        self.logger = get_logger()
        self.system = platform.system()
        self.is_arm = platform.machine().startswith(("arm", "aarch"))
        self._backend: VolumeBackend = self._create_backend()

    def _create_backend(self) -> VolumeBackend:
        if self.system == "Windows":
            from .windows import WindowsVolumeBackend

            return WindowsVolumeBackend()
        if self.system == "Darwin":
            from .macos import MacosVolumeBackend

            return MacosVolumeBackend()

        self.logger.warning(f"Unsupported OS for volume control: {self.system}")
        raise NotImplementedError(
            f"XiaoDesk volume control only supports Windows and macOS (got: {self.system})"
        )

    def get_volume(self) -> int:
        """Get current output volume (0-100)."""
        return self._backend.get_volume()

    def set_volume(self, volume: int) -> None:
        """Set output volume (0-100)."""
        volume = max(0, min(100, volume))
        self._backend.set_volume(volume)

    @staticmethod
    def check_dependencies() -> bool:
        """Check platform dependencies for volume control."""
        system = platform.system()
        missing: list[str] = []

        if system == "Windows":
            for module in ("pycaw", "comtypes"):
                try:
                    __import__(module)
                except ImportError:
                    missing.append(module)
        elif system == "Darwin":
            if not shutil.which("osascript"):
                missing.append("osascript")
        else:
            logger = get_logger()
            logger.warning(f"Unsupported OS: {system} (only Windows and macOS are supported)")
            return False

        if not missing:
            return True
        logger = get_logger()
        logger.warning(f"Missing volume control dependencies: {', '.join(missing)}")
        if system == "Windows":
            logger.warning(f"Install with: pip install {' '.join(missing)}")
        return False
