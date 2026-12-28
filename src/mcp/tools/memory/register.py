"""MCP tool registration for Obsidian-compatible Markdown memory vault (memory.*)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.logging import get_logger
from src.mcp.tooling import McpTool, Property, PropertyList, PropertyType

from .service import MemoryVaultService

logger = get_logger()


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def register_memory_tools(
    add_tool: Callable[[McpTool], None],
    *,
    service: MemoryVaultService | None = None,
    vault_dir: Path | None = None,
    log_dir: Path | None = None,
    output_dir: Path | None = None,
    skill_memory: Any = None,
    agent_orchestrator: Any = None,
) -> MemoryVaultService:
    """Register memory.* tools for Obsidian-compatible history, notes, habits, and lessons."""
    svc = (
        service
        if service is not None
        else MemoryVaultService(
            vault_dir=vault_dir,
            log_dir=log_dir,
            output_dir=output_dir,
            skill_memory=skill_memory,
            agent_orchestrator=agent_orchestrator,
        )
    )

    async def _get_recent(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.get_recent(
                    days=int(args.get("days", 2) or 2),
                    max_chars=int(args.get("max_chars", 4500) or 4500),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _save_note(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.save_note(
                    str(args.get("title") or ""),
                    str(args.get("content") or ""),
                    folder=str(args.get("folder") or "notes"),
                    tags=str(args.get("tags") or ""),
                    next_steps=str(args.get("next_steps") or ""),
                    append=bool(args.get("append", False)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _search(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.search(
                    str(args.get("query") or ""),
                    folder=str(args.get("folder") or ""),
                    limit=int(args.get("limit", 10) or 10),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _read_note(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.read_note(
                    str(args.get("path") or ""),
                    offset=int(args.get("offset", 0) or 0),
                    max_chars=int(args.get("max_chars", 4000) or 4000),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _delete_note(args: dict[str, Any]) -> str:
        try:
            return _dump(await svc.delete_note(str(args.get("path") or "")))
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    tools = [
        McpTool(
            "memory.get_recent",
            "Call at the start of a session or when asked to continue/recall: returns current date/time, last actions, recent session notes & next_steps, recent/top websites, top apps, top files, reliable skills, unfinished tasks, and repeated-failure patterns to AVOID.",
            PropertyList(
                [
                    Property(
                        "days",
                        PropertyType.INTEGER,
                        default_value=2,
                        min_value=1,
                        max_value=14,
                    ),
                    Property(
                        "max_chars",
                        PropertyType.INTEGER,
                        default_value=4500,
                        min_value=800,
                        max_value=12000,
                    ),
                ]
            ),
            _get_recent,
        ),
        McpTool(
            "memory.save_note",
            "Save a timestamped Obsidian-compatible Markdown note (with YAML frontmatter, tags, and [[wikilink]]). Use folder='sessions' for conversation summaries/next_steps, 'lessons' for what worked vs failed, or 'notes' for long-term user preferences/facts.",
            PropertyList(
                [
                    Property("title", PropertyType.STRING),
                    Property("content", PropertyType.STRING),
                    Property("folder", PropertyType.STRING, default_value="notes"),
                    Property("tags", PropertyType.STRING, default_value=""),
                    Property("next_steps", PropertyType.STRING, default_value=""),
                    Property("append", PropertyType.BOOLEAN, default_value=False),
                ]
            ),
            _save_note,
        ),
        McpTool(
            "memory.search",
            "Search all Markdown notes/daily logs/lessons in the Obsidian vault and recent tool_calls.jsonl audit summaries by keyword.",
            PropertyList(
                [
                    Property("query", PropertyType.STRING),
                    Property("folder", PropertyType.STRING, default_value=""),
                    Property(
                        "limit",
                        PropertyType.INTEGER,
                        default_value=10,
                        min_value=1,
                        max_value=30,
                    ),
                ]
            ),
            _search,
        ),
        McpTool(
            "memory.read_note",
            "Read a Markdown file inside the Obsidian vault (e.g. 'profile/HABITS.md', 'lessons/AUTO_LESSONS.md', 'daily/2026-12-28.md', or 'notes/foo.md') with offset pagination.",
            PropertyList(
                [
                    Property("path", PropertyType.STRING),
                    Property(
                        "offset",
                        PropertyType.INTEGER,
                        default_value=0,
                        min_value=0,
                        max_value=500000,
                    ),
                    Property(
                        "max_chars",
                        PropertyType.INTEGER,
                        default_value=4000,
                        min_value=200,
                        max_value=16000,
                    ),
                ]
            ),
            _read_note,
        ),
        McpTool(
            "memory.delete_note",
            "Delete a Markdown note inside the Obsidian vault by relative path (cannot delete _INDEX.md or paths outside the vault).",
            PropertyList([Property("path", PropertyType.STRING)]),
            _delete_note,
        ),
    ]

    for tool in tools:
        add_tool(tool)
    logger.info("Registered %d Obsidian memory vault MCP tools (memory.*)", len(tools))
    return svc
