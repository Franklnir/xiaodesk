"""Standard MCP stdio transport (compatible with mcp_pipe.py, xiaozhi-esp32-server, Claude, Antigravity)."""

from __future__ import annotations

import asyncio
import json
import sys

from src.logging import get_logger
from src.mcp.mcp_server import McpServer

logger = get_logger("stdio_bridge")


async def run_stdio_bridge(server: McpServer) -> None:
    """Serve newline-delimited JSON-RPC 2.0 over stdin/stdout (logs stay on stderr)."""
    logger.info("Starting stdio MCP server (%d tools ready).", len(server.tools))
    loop = asyncio.get_running_loop()
    write_lock = asyncio.Lock()

    def _write_line(payload: str) -> None:
        sys.stdout.write(payload + "\n")
        sys.stdout.flush()

    async def _send(raw: str) -> None:
        async with write_lock:
            await loop.run_in_executor(None, _write_line, raw)

    server.set_send_callback(_send)
    try:
        while True:
            line = await asyncio.to_thread(sys.stdin.readline)
            if not line:
                logger.info("EOF on stdin; exiting stdio MCP server.")
                break
            line = line.strip()
            if not line:
                continue
            response = await server.handle_message(line)
            if response is not None:
                await _send(json.dumps(response, ensure_ascii=False))
    finally:
        server.set_send_callback(None)
