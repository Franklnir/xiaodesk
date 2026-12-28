"""Helpers for reading, detecting, and deleting saved Xiaozhi MCP endpoints."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from src.utils.common_utils import atomic_write_text

_ENV_ENDPOINT_KEYS = ("XIAOZHI_MCP_ENDPOINT", "MCP_ENDPOINT")


def load_config(config_path: Path) -> dict[str, Any]:
    if not config_path.is_file():
        return {}
    return json.loads(config_path.read_text(encoding="utf-8-sig"))


def save_config(config_path: Path, config: dict[str, Any]) -> None:
    text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    atomic_write_text(config_path, text)


def _read_env_endpoint(env_path: Path) -> tuple[str, str]:
    """Return (value, key_name) if an endpoint key in .env has a non-empty value."""
    if not env_path.is_file():
        return "", ""
    for raw_line in env_path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        val = value.strip().strip('"').strip("'")
        if key in _ENV_ENDPOINT_KEYS and val:
            return val, key
    return "", ""


def detect_endpoint_source(
    cli_endpoint: str | None,
    config: dict[str, Any],
    *,
    env_path: Path | None = None,
) -> tuple[str, str]:
    """Return (endpoint_url, source_label)."""
    cli_val = (cli_endpoint or "").strip()
    if cli_val:
        return cli_val, "--endpoint"

    for key in _ENV_ENDPOINT_KEYS:
        env_val = os.environ.get(key, "").strip()
        if env_val:
            return env_val, f"env:{key}"

    if env_path is not None:
        file_val, file_key = _read_env_endpoint(env_path)
        if file_val:
            return file_val, f".env:{file_key}"

    cfg_val = str(config.get("mcp_endpoint") or "").strip()
    if cfg_val:
        return cfg_val, "config.json"

    return "", ""


def clear_env_endpoint(env_path: Path) -> list[str]:
    """Clear XIAOZHI_MCP_ENDPOINT / MCP_ENDPOINT inside .env without touching other lines."""
    if not env_path.is_file():
        return []
    raw_text = env_path.read_text(encoding="utf-8-sig", errors="ignore")
    lines = raw_text.splitlines()
    cleared_keys: list[str] = []
    updated: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, value = stripped.split("=", 1)
            key_clean = key.strip()
            val_clean = value.strip().strip('"').strip("'")
            if key_clean in _ENV_ENDPOINT_KEYS and val_clean:
                updated.append(f"{key_clean}=")
                cleared_keys.append(key_clean)
                continue
        updated.append(line)
    if cleared_keys:
        newline = "\r\n" if "\r\n" in raw_text else "\n"
        atomic_write_text(env_path, newline.join(updated) + newline)
    return cleared_keys


def clear_saved_mcp_endpoint(
    config_path: Path,
    config: dict[str, Any],
    *,
    env_path: Path | None = None,
) -> list[str]:
    """Remove saved MCP endpoint from config.json, .env (if present), and current process env."""
    cleared_from: list[str] = []

    if str(config.get("mcp_endpoint") or "").strip():
        config["mcp_endpoint"] = ""
        save_config(config_path, config)
        cleared_from.append("config.json")
    elif config_path.is_file():
        disk_cfg = load_config(config_path)
        if str(disk_cfg.get("mcp_endpoint") or "").strip():
            disk_cfg["mcp_endpoint"] = ""
            save_config(config_path, disk_cfg)
            config["mcp_endpoint"] = ""
            cleared_from.append("config.json")

    if env_path is not None:
        env_keys = clear_env_endpoint(env_path)
        if env_keys:
            cleared_from.append(f".env ({', '.join(env_keys)})")

    for key in _ENV_ENDPOINT_KEYS:
        if os.environ.get(key, "").strip():
            os.environ.pop(key, None)
            if not any(item.startswith(".env") for item in cleared_from):
                cleared_from.append(f"env:{key}")

    return cleared_from
