"""Project-local directory helpers for data/ and logs/."""

from __future__ import annotations

from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def get_project_root() -> Path:
    return _PROJECT_ROOT


def get_user_data_dir() -> Path:
    path = _PROJECT_ROOT / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_log_dir() -> Path:
    path = _PROJECT_ROOT / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path
