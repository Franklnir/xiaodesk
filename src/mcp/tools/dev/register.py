"""MCP tool registration for coding, file editing, and script execution."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from src.logging import get_logger
from src.mcp.tooling import McpTool, Property, PropertyList, PropertyType

from .service import DevWorkspaceService

logger = get_logger()


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def register_dev_tools(
    add_tool: Callable[[McpTool], None],
    service: DevWorkspaceService | None = None,
) -> DevWorkspaceService:
    """Register dev.* coding, file manipulation, and command execution MCP tools."""
    svc = service if service is not None else DevWorkspaceService()

    async def _list_files(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.list_files(
                    str(args.get("path") or ""),
                    pattern=str(args.get("pattern") or ""),
                    limit=int(args.get("limit", 80) or 80),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _read_file(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.read_file(
                    str(args.get("path") or ""),
                    start_line=int(args.get("start_line", 1) or 1),
                    end_line=int(args.get("end_line", 80) or 80),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _write_file(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.write_file(
                    str(args.get("path") or ""),
                    str(args.get("content") or ""),
                    overwrite=bool(args.get("overwrite", True)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _edit_file(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.edit_file(
                    str(args.get("path") or ""),
                    str(args.get("old_text") or ""),
                    str(args.get("new_text") or ""),
                    replace_all=bool(args.get("replace_all", False)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _run_command(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.run_command(
                    str(args.get("command") or ""),
                    cwd=str(args.get("cwd") or ""),
                    timeout_seconds=int(args.get("timeout_seconds", 60) or 60),
                )
            )
        except Exception as exc:
            logger.warning("[dev.run_command] 参数或执行异常: %s", exc)
            return _dump({"status": "error", "message": str(exc)})

    async def _search_files(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.search_files(
                    str(args.get("query") or ""),
                    path=str(args.get("path") or ""),
                    content_query=str(args.get("content_query") or ""),
                    limit=int(args.get("limit", 40) or 40),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _read_document(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.read_document(
                    str(args.get("path") or ""),
                    mode=str(args.get("mode") or "outline"),
                    unit_start=int(args.get("unit_start", 1) or 1),
                    unit_end=int(args.get("unit_end", 0) or 0),
                    query=str(args.get("query") or ""),
                    section_query=str(args.get("section_query") or ""),
                    max_chars=int(args.get("max_chars", 7000) or 7000),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _office_cli(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.office_cli(
                    str(args.get("action") or "status"),
                    path=str(args.get("path") or ""),
                    output_path=str(args.get("output_path") or ""),
                    view_mode=str(args.get("view_mode") or "outline"),
                    commands=args.get("commands") if args.get("commands") is not None else "",
                    merge_data=args.get("merge_data") if args.get("merge_data") is not None else "",
                    help_target=str(args.get("help_target") or ""),
                    auto_close=bool(args.get("auto_close", True)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    tools = [
        McpTool(
            "dev.list_files",
            "List files and folders in a folder, sorted newest first (modified_at desc). Each entry includes type (file/dir), modified_at, and size for files. Defaults to Documents/XiaoDesk/Output when path is empty.",
            PropertyList(
                [
                    Property("path", PropertyType.STRING, default_value=""),
                    Property("pattern", PropertyType.STRING, default_value=""),
                    Property(
                        "limit",
                        PropertyType.INTEGER,
                        default_value=80,
                        min_value=1,
                        max_value=200,
                    ),
                ]
            ),
            _list_files,
        ),
        McpTool(
            "dev.read_file",
            "Read lines from a script or text file (with line numbers) before editing or explaining it.",
            PropertyList(
                [
                    Property("path", PropertyType.STRING),
                    Property("start_line", PropertyType.INTEGER, default_value=1, min_value=1),
                    Property("end_line", PropertyType.INTEGER, default_value=80, min_value=1),
                ]
            ),
            _read_file,
        ),
        McpTool(
            "dev.write_file",
            "Create or overwrite a file (PDF/Excel/Audit/Markdown/script). Relative paths save into Documents/XiaoDesk/Output (use PDF/, Excel/, Audit/, Docs/ subfolders when helpful). Always tell the user the saved file path and remind them they can check it via 'xiaodesk web' or 'xiaodesk open'.",
            PropertyList(
                [
                    Property("path", PropertyType.STRING),
                    Property("content", PropertyType.STRING),
                    Property("overwrite", PropertyType.BOOLEAN, default_value=True),
                ]
            ),
            _write_file,
        ),
        McpTool(
            "dev.edit_file",
            "Edit an existing script/text file by replacing an exact old_text snippet with new_text.",
            PropertyList(
                [
                    Property("path", PropertyType.STRING),
                    Property("old_text", PropertyType.STRING),
                    Property("new_text", PropertyType.STRING),
                    Property("replace_all", PropertyType.BOOLEAN, default_value=False),
                ]
            ),
            _edit_file,
        ),
        McpTool(
            "dev.run_command",
            "Run a Python/PowerShell/batch script or CLI command (default cwd Documents/XiaoDesk/Output) and return exit_code, stdout, stderr.",
            PropertyList(
                [
                    Property("command", PropertyType.STRING),
                    Property("cwd", PropertyType.STRING, default_value=""),
                    Property(
                        "timeout_seconds",
                        PropertyType.INTEGER,
                        default_value=60,
                        min_value=1,
                        max_value=300,
                    ),
                ]
            ),
            _run_command,
        ),
        McpTool(
            "dev.search_files",
            "Recursively search files AND folders by name/extension ('query', e.g. 'skripsi' or '*.pdf') and/or text inside files ('content_query') across Desktop/Documents/Downloads/Output or a specific safe folder. Results include modified_at and are sorted newest first (modified_at desc). Automatically skips protected system folders and secret files (.env, config.json, cookies, keys).",
            PropertyList(
                [
                    Property("query", PropertyType.STRING, default_value=""),
                    Property("path", PropertyType.STRING, default_value=""),
                    Property("content_query", PropertyType.STRING, default_value=""),
                    Property("limit", PropertyType.INTEGER, default_value=40, min_value=1, max_value=100),
                ]
            ),
            _search_files,
        ),
        McpTool(
            "dev.read_document",
            "Read and summarize structured documents (.pdf, .pptx, .docx, .xlsx, .csv, .md, .txt) cleanly without temp scripts. Modes: 'outline' (cover + list of pages/slides/chapters/sheets), 'content' (read by page/slide range unit_start..unit_end or section_query), 'search' (find exact page/slide/sheet matching query, e.g. Slide 71). Respects protected config/system guards.",
            PropertyList(
                [
                    Property("path", PropertyType.STRING),
                    Property("mode", PropertyType.STRING, default_value="outline"),
                    Property("unit_start", PropertyType.INTEGER, default_value=1, min_value=1),
                    Property("unit_end", PropertyType.INTEGER, default_value=0, min_value=0),
                    Property("query", PropertyType.STRING, default_value=""),
                    Property("section_query", PropertyType.STRING, default_value=""),
                    Property("max_chars", PropertyType.INTEGER, default_value=7000, min_value=500, max_value=14000),
                ]
            ),
            _read_document,
        ),
        McpTool(
            "dev.office_cli",
            "Rich Office document (.docx, .xlsx, .pptx) builder, editor, validator, and formula/visual inspector powered by OfficeCLI without needing MS Office. Actions: status | help | create | batch | view (outline/text/stats/issues/html/screenshot) | validate | merge | close. Auto-closes resident lock cleanly when auto_close=true.",
            PropertyList(
                [
                    Property("action", PropertyType.STRING, default_value="status"),
                    Property("path", PropertyType.STRING, default_value=""),
                    Property("output_path", PropertyType.STRING, default_value=""),
                    Property("view_mode", PropertyType.STRING, default_value="outline"),
                    Property("commands", PropertyType.STRING, default_value=""),
                    Property("merge_data", PropertyType.STRING, default_value=""),
                    Property("help_target", PropertyType.STRING, default_value=""),
                    Property("auto_close", PropertyType.BOOLEAN, default_value=True),
                ]
            ),
            _office_cli,
        ),
    ]

    for tool in tools:
        add_tool(tool)
    logger.info("已注册 %d 个开发与脚本 MCP 工具 (dev.*)", len(tools))
    return svc
