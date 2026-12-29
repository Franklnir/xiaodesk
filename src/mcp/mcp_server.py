"""Lean MCP JSON-RPC 2.0 server for Xiaozhi ESP32 PC control."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from src.constants.system import SystemConstants
from src.logging import get_logger
from src.mcp.tooling import McpTool
from src.utils.platform_support import (
    get_ego_unsupported_reason,
    is_browser_agent_supported,
)
from src.utils.tool_call_logger import record_tool_call

logger = get_logger("mcp")

MCP_PROTOCOL_VERSION = "2024-11-05"
ALL_NAMESPACES = (
    "desktop",
    "app",
    "volume",
    "dev",
    "agent",
    "skills",
    "memory",
    "xiaodesk",
    "automation",
    "ego",
    "cli_anything",
)
DEFAULT_NAMESPACES = (
    "desktop",
    "app",
    "volume",
    "dev",
    "agent",
    "skills",
    "memory",
    "xiaodesk",
)

_MAX_SAFE_INT = (1 << 53) - 1
_JSONRPC_PARSE_ERROR = -32700
_JSONRPC_INVALID_REQUEST = -32600
_JSONRPC_METHOD_NOT_FOUND = -32601
_JSONRPC_INVALID_PARAMS = -32602
_JSONRPC_INTERNAL_ERROR = -32603

SendCallback = Callable[[str], Awaitable[None]]
EventCallback = Callable[[str, dict[str, Any]], None]


def _is_valid_request_id(request_id: Any) -> bool:
    if isinstance(request_id, str):
        return True
    if isinstance(request_id, int) and not isinstance(request_id, bool):
        return abs(request_id) <= _MAX_SAFE_INT
    return False


class McpServer:
    """Minimal MCP server exposing only PC-control tool namespaces."""

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        automation_runtime_provider: Callable[[], tuple[Any, Any, Any]] | None = None,
        pinned_log_dir: Path | None = None,
    ):
        self.config = config or {}
        self.tools: list[McpTool] = []
        self._send_callback: SendCallback | None = None
        self._event_callback: EventCallback | None = None
        self._agent_orchestrator: Any = None
        self._memory_vault: Any = None
        self._skill_memory: Any = None
        self._dashboard_handle: Any = None
        self._pinned_log_dir: Path | None = Path(pinned_log_dir).resolve() if pinned_log_dir is not None else None
        self._log_dir: Path | None = self._pinned_log_dir
        self._session_direct_tool_calls = 0
        self._automation_runtime_provider = automation_runtime_provider

    def set_send_callback(self, callback: SendCallback | None) -> None:
        self._send_callback = callback

    def set_event_callback(self, callback: EventCallback | None) -> None:
        self._event_callback = callback

    def _emit_event(self, event: str, data: dict[str, Any] | None = None) -> None:
        if self._event_callback is not None:
            try:
                self._event_callback(event, data or {})
            except Exception:
                pass

    def _server_info(self) -> dict[str, str]:
        return {
            "name": str(self.config.get("server_name") or SystemConstants.APP_NAME),
            "version": str(self.config.get("server_version") or SystemConstants.APP_VERSION),
        }

    def _disabled_tools(self) -> set[str]:
        raw = self.config.get("disabled_tools") or []
        if isinstance(raw, str):
            raw = [raw]
        return {str(item).strip() for item in raw if str(item).strip()}

    def _enabled_namespaces(self) -> set[str]:
        raw = self.config.get("enabled_namespaces")
        if raw is None:
            return set(DEFAULT_NAMESPACES)
        return {str(item).strip() for item in raw if str(item).strip()}

    def register_tools(self) -> None:
        enabled = self._enabled_namespaces()
        staged: list[McpTool] = []
        skill_memory = None

        if "volume" in enabled:
            from src.mcp.tools.volume import register_volume_tools

            register_volume_tools(staged.append)

        if "app" in enabled:
            from src.mcp.tools.app import register_app_tools

            register_app_tools(staged.append)

        if "desktop" in enabled:
            from src.mcp.tools.desktop import register_desktop_tools

            register_desktop_tools(staged.append)

        from src.utils.user_hub import ensure_user_hub, resolve_log_dir, resolve_output_dir, resolve_vault_dir

        if self._pinned_log_dir is not None:
            self._pinned_log_dir.mkdir(parents=True, exist_ok=True)
            self._log_dir = self._pinned_log_dir
        elif "memory" in enabled:
            hub = ensure_user_hub(self.config)
            self._log_dir = hub["logs"]
        elif any(str(self.config.get(k) or "").strip() for k in ("home_dir", "log_dir")):
            self._log_dir = resolve_log_dir(self.config)
            self._log_dir.mkdir(parents=True, exist_ok=True)
        else:
            self._log_dir = None

        if "dev" in enabled:
            from src.mcp.tools.dev import register_dev_tools
            from src.mcp.tools.dev.service import DevWorkspaceService

            dev_ws = resolve_output_dir(self.config)
            dev_ws.mkdir(parents=True, exist_ok=True)
            register_dev_tools(staged.append, service=DevWorkspaceService(workspace=dev_ws))

        if "skills" in enabled:
            from src.mcp.tools.skills import register_skill_tools

            skill_memory = register_skill_tools(staged.append)
            self._skill_memory = skill_memory

        if "cli_anything" in enabled:
            from src.mcp.tools.cli_anything import register_cli_anything_tools

            register_cli_anything_tools(staged.append)

        if "ego" in enabled:
            if is_browser_agent_supported():
                from src.mcp.tools.ego import register_ego_tools

                cred_resolver = None
                if self._automation_runtime_provider is not None:
                    def _resolve_node_cred(nd_id: str = "", email: str = "") -> dict[str, Any] | None:
                        try:
                            db, _, _ = self._automation_runtime_provider()
                            if db is not None and hasattr(db, "resolve_node_credential"):
                                return db.resolve_node_credential(nd_id=nd_id, email=email)
                        except Exception:
                            return None
                        return None
                    cred_resolver = _resolve_node_cred

                register_ego_tools(
                    staged.append,
                    memory_service=skill_memory,
                    output_dir=resolve_output_dir(self.config),
                    node_credential_resolver=cred_resolver,
                )
            else:
                logger.warning("Skipping ego.*: %s", get_ego_unsupported_reason())

        if "agent" in enabled:
            from src.mcp.tools.agent import register_agent_tools

            self._agent_orchestrator = register_agent_tools(
                staged.append,
                tool_executor=self._execute_internal_tool,
                memory_service=skill_memory,
            )

        if "memory" in enabled:
            from src.mcp.tools.memory import register_memory_tools

            self._memory_vault = register_memory_tools(
                staged.append,
                vault_dir=resolve_vault_dir(self.config),
                log_dir=resolve_log_dir(self.config),
                output_dir=resolve_output_dir(self.config),
                skill_memory=skill_memory,
                agent_orchestrator=self._agent_orchestrator,
            )

        if "automation" in enabled:
            from src.mcp.tools.automation import register_automation_tools

            register_automation_tools(
                staged.append,
                config=self.config,
                runtime_provider=self._automation_runtime_provider,
            )

        if "xiaodesk" in enabled:
            from src.mcp.tools.xiaodesk import register_xiaodesk_tools

            self._dashboard_handle = register_xiaodesk_tools(
                staged.append,
                config=self.config,
                server=self,
                dashboard_handle=self._dashboard_handle,
            )

        disabled = self._disabled_tools()
        seen: set[str] = set()
        final_tools: list[McpTool] = []
        for tool in staged:
            if tool.name in seen:
                raise ValueError(f"Tool name conflict: {tool.name}")
            seen.add(tool.name)
            if tool.name in disabled:
                continue
            final_tools.append(tool)

        self.tools = final_tools
        ns = self.namespace_counts()
        summary = ", ".join(f"{k}({v})" for k, v in sorted(ns.items()))
        logger.info(
            "Registered %d MCP tools across %d namespaces: %s",
            len(self.tools),
            len(ns),
            summary or "(none)",
        )

    def namespace_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for tool in self.tools:
            if tool.name.startswith("self."):
                parts = tool.name.split(".")
                ns = ".".join(parts[:2]) if len(parts) >= 2 else "self"
            elif "." in tool.name:
                ns = tool.name.split(".", 1)[0]
            else:
                ns = "core"
            counts[ns] = counts.get(ns, 0) + 1
        return counts

    def tools_list_payload_bytes(self) -> int:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"tools": [t.to_json() for t in self.tools]},
        }
        return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    async def handle_message(self, message: str | dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request and return the response dict (or None for notifications)."""
        request_id: int | str | None = None
        try:
            if isinstance(message, str):
                try:
                    data = json.loads(message)
                except json.JSONDecodeError as exc:
                    logger.error("Invalid JSON in MCP message: %s", exc)
                    return self._error_response(None, "Parse error", _JSONRPC_PARSE_ERROR)
            else:
                data = message

            if not isinstance(data, dict):
                return self._error_response(None, "Invalid Request", _JSONRPC_INVALID_REQUEST)

            has_id = "id" in data
            if has_id:
                raw_id = data.get("id")
                if not _is_valid_request_id(raw_id):
                    return self._error_response(None, "Invalid request id", _JSONRPC_INVALID_REQUEST)
                request_id = raw_id

            if data.get("jsonrpc") != "2.0":
                if request_id is not None:
                    return self._error_response(request_id, "Invalid JSON-RPC version", _JSONRPC_INVALID_REQUEST)
                return None

            method = data.get("method")
            if not isinstance(method, str) or not method:
                if request_id is not None:
                    return self._error_response(request_id, "Missing method", _JSONRPC_INVALID_REQUEST)
                return None

            if not has_id or method.startswith("notifications/"):
                logger.debug("Ignoring notification: %s", method)
                return None

            params = data.get("params")
            if params is None:
                params = {}
            if not isinstance(params, dict):
                return self._error_response(request_id, "Invalid params", _JSONRPC_INVALID_PARAMS)

            assert request_id is not None
            if method == "initialize":
                return self._handle_initialize(request_id)
            if method == "ping":
                return self._result_response(request_id, {})
            if method == "tools/list":
                return self._handle_tools_list(request_id, params)
            if method == "tools/call":
                return await self._handle_tool_call(request_id, params)

            logger.warning("Method not found: %s", method)
            return self._error_response(request_id, f"Method not found: {method}", _JSONRPC_METHOD_NOT_FOUND)
        except Exception as exc:
            logger.error("Error handling MCP message: %s", exc, exc_info=True)
            if request_id is not None:
                return self._error_response(request_id, str(exc), _JSONRPC_INTERNAL_ERROR)
            return None

    async def parse_message(self, message: str | dict[str, Any]) -> None:
        response = await self.handle_message(message)
        if response is not None and self._send_callback is not None:
            await self._send_callback(json.dumps(response, ensure_ascii=False))

    def _handle_initialize(self, request_id: int | str) -> dict[str, Any]:
        self._session_direct_tool_calls = 0
        self._emit_event("initialize", {"protocolVersion": MCP_PROTOCOL_VERSION})
        return self._result_response(
            request_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": self._server_info(),
            },
        )

    def _handle_tools_list(self, request_id: int | str, params: dict[str, Any]) -> dict[str, Any]:
        cursor = params.get("cursor", "")
        if not isinstance(cursor, str):
            return self._error_response(request_id, "Invalid tools/list cursor", _JSONRPC_INVALID_PARAMS)

        start = 0
        if cursor:
            start = next((i for i, t in enumerate(self.tools) if t.name == cursor), -1)
            if start < 0:
                return self._error_response(request_id, "Unknown tools/list cursor", _JSONRPC_INVALID_PARAMS)

        max_bytes = int(self.config.get("max_tools_list_bytes") or 0)
        if max_bytes <= 0:
            return self._result_response(
                request_id,
                {"tools": [t.to_json() for t in self.tools[start:]]},
            )

        items: list[dict[str, Any]] = []
        next_cursor: str | None = None
        for idx in range(start, len(self.tools)):
            cand_cursor = self.tools[idx + 1].name if idx + 1 < len(self.tools) else None
            cand_result: dict[str, Any] = {"tools": items + [self.tools[idx].to_json()]}
            if cand_cursor is not None:
                cand_result["nextCursor"] = cand_cursor
            payload = self._result_response(request_id, cand_result)
            size = len(json.dumps(payload, ensure_ascii=True).encode("utf-8"))
            if size > max_bytes and items:
                break
            if size > max_bytes and not items:
                return self._error_response(
                    request_id,
                    "Tool definition exceeds max_tools_list_bytes",
                    _JSONRPC_INTERNAL_ERROR,
                )
            items.append(self.tools[idx].to_json())
            next_cursor = cand_cursor

        result: dict[str, Any] = {"tools": items}
        if next_cursor is not None:
            result["nextCursor"] = next_cursor
        return self._result_response(request_id, result)

    async def _handle_tool_call(self, request_id: int | str, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return self._error_response(request_id, "Missing tool name", _JSONRPC_INVALID_PARAMS)

        tool = next((t for t in self.tools if t.name == tool_name), None)
        if tool is None:
            return self._error_response(request_id, f"Unknown or disabled tool: {tool_name}", _JSONRPC_INVALID_PARAMS)

        arguments = params.get("arguments") or {}
        t0 = time.perf_counter()
        raw_result = await tool.call(arguments)
        duration_ms = int((time.perf_counter() - t0) * 1000)

        parsed = json.loads(raw_result)
        failure = self._extract_failure_summary(parsed)
        summary = self._build_tool_summary(tool_name, arguments, parsed)
        from src.mcp.tools.memory.service import redact_secrets

        args_preview = redact_secrets(json.dumps(arguments, ensure_ascii=False))[:600]
        res_text = ""
        if isinstance(parsed, dict) and isinstance(parsed.get("content"), list) and parsed["content"]:
            res_text = str(parsed["content"][0].get("text") or "")
        result_preview = redact_secrets(res_text)[:900]
        if failure:
            logger.warning("tool %s failed (%dms): %s", tool_name, duration_ms, failure)
            record_tool_call(tool_name, success=False, duration_ms=duration_ms, error=failure, summary=summary, log_dir=self._log_dir)
            self._emit_event("tool_call", {
                "tool": tool_name,
                "success": False,
                "duration_ms": duration_ms,
                "error": failure,
                "summary": summary,
                "arguments_preview": args_preview,
                "result_preview": result_preview,
            })
        else:
            logger.info("tool %s ok (%dms)", tool_name, duration_ms)
            record_tool_call(tool_name, success=True, duration_ms=duration_ms, summary=summary, log_dir=self._log_dir)
            self._emit_event("tool_call", {
                "tool": tool_name,
                "success": True,
                "duration_ms": duration_ms,
                "summary": summary,
                "arguments_preview": args_preview,
                "result_preview": result_preview,
            })

        if self._memory_vault is not None:
            try:
                learn_warning = self._memory_vault.record_tool_event(
                    tool_name,
                    arguments if isinstance(arguments, dict) else {},
                    success=not bool(failure),
                    duration_ms=duration_ms,
                    error=failure or "",
                    summary=summary,
                    parsed_result=parsed,
                )
                if learn_warning and isinstance(parsed, dict) and isinstance(parsed.get("content"), list):
                    parsed["content"].append({"type": "text", "text": learn_warning})
            except Exception as exc:
                logger.debug("Memory vault event recording skipped: %s", exc)

        if self.config.get("allow_session_guard_hint", True) and self._agent_orchestrator is not None:
            self._maybe_attach_session_guard(tool_name, parsed)

        return self._result_response(request_id, parsed)

    async def _execute_internal_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        tool = next((t for t in self.tools if t.name == tool_name), None)
        if tool is None:
            raise ValueError(f"Unknown or disabled tool: {tool_name}")
        return json.loads(await tool.call(arguments))

    def _maybe_attach_session_guard(self, tool_name: str, parsed_result: Any) -> None:
        if not isinstance(parsed_result, dict) or tool_name.startswith("agent."):
            return
        self._session_direct_tool_calls += 1
        count = self._session_direct_tool_calls
        if count >= 8 and (count == 8 or (count - 8) % 4 == 0):
            content = parsed_result.get("content")
            if isinstance(content, list):
                content.append(
                    {
                        "type": "text",
                        "text": (
                            f"[Session Guard] {count} direct tool calls used in this session. "
                            "For long multi-step work, use agent.start_task so execution continues "
                            "safely in the background without timing out Xiaozhi ESP32 turns."
                        ),
                    }
                )

    @staticmethod
    def _build_tool_summary(tool_name: str, arguments: Any, parsed_result: Any) -> str:
        from src.mcp.tools.memory.service import redact_secrets

        args = arguments if isinstance(arguments, dict) else {}
        parts: list[str] = []
        for key in ("url", "title", "app_name", "app_or_title", "path", "name", "action", "target", "query", "command", "goal"):
            val = args.get(key)
            if val is not None and str(val).strip():
                parts.append(f"{key}={redact_secrets(str(val).strip())[:60]}")
                if len(parts) >= 2:
                    break
        if not parts and isinstance(parsed_result, dict):
            content = parsed_result.get("content")
            if isinstance(content, list) and content and isinstance(content[0], dict):
                raw_text = str(content[0].get("text") or "").strip()
                if raw_text.startswith("{"):
                    try:
                        inner = json.loads(raw_text)
                        if isinstance(inner, dict):
                            for key in ("title", "url", "status"):
                                if inner.get(key):
                                    parts.append(f"{key}={redact_secrets(str(inner[key]))[:60]}")
                                    if len(parts) >= 2:
                                        break
                    except Exception:
                        pass
        return redact_secrets(", ".join(parts))[:180]

    @staticmethod
    def _extract_failure_summary(parsed_result: Any) -> str | None:
        if not isinstance(parsed_result, dict):
            return None
        if parsed_result.get("isError"):
            content = parsed_result.get("content")
            if isinstance(content, list) and content and isinstance(content[0], dict):
                return str(content[0].get("text") or "isError=True")[:240]
            return "isError=True"
        content = parsed_result.get("content")
        if not isinstance(content, list):
            return None
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "text":
                continue
            raw_text = str(item.get("text") or "").strip()
            if not raw_text.startswith("{"):
                continue
            try:
                payload = json.loads(raw_text)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            status = str(payload.get("status") or "").lower()
            if status in ("error", "timeout", "failed"):
                detail = payload.get("message") or payload.get("error") or payload.get("stderr") or status
                return f"status={status}: {str(detail)[:200]}"
            if payload.get("success") is False:
                detail = payload.get("message") or payload.get("error") or "success=False"
                return f"success=False: {str(detail)[:200]}"
        return None

    @staticmethod
    def _result_response(request_id: int | str, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error_response(request_id: int | str | None, message: str, code: int) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }
