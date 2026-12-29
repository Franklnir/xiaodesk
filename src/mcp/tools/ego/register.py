"""MCP tool registration for Ego Lite (ego-browser) automation."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.logging import get_logger
from src.mcp.tooling import McpTool, Property, PropertyList, PropertyType

from .service import EgoBrowserService

logger = get_logger()


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def register_ego_tools(
    add_tool: Callable[[McpTool], None],
    service: EgoBrowserService | None = None,
    memory_service=None,
    output_dir: Path | None = None,
    node_credential_resolver: Callable[[str, str], dict[str, Any] | None] | None = None,
) -> EgoBrowserService:
    """Register ego.* Ego Lite browser automation MCP tools."""
    svc = (
        service
        if service is not None
        else EgoBrowserService(
            memory_service=memory_service,
            output_dir=output_dir,
            node_credential_resolver=node_credential_resolver,
        )
    )
    if service is not None and node_credential_resolver is not None:
        svc.set_node_credential_resolver(node_credential_resolver)

    async def _find(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.find_website(
                    str(args.get("query") or ""),
                    limit=int(args.get("limit", 5) or 5),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _open(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.open_url(
                    str(args.get("url") or ""),
                    space=str(args.get("space") or "xiaovox"),
                    account=str(args.get("account") or ""),
                    page_label=str(args.get("page_label") or "p1"),
                    new_tab=bool(args.get("new_tab", False)),
                    reuse_existing=bool(args.get("reuse_existing", True)),
                    bring_to_front=bool(args.get("bring_to_front", True)),
                    snapshot_scope=str(args.get("snapshot_scope") or "only_within_viewport"),
                    strict_space=bool(args.get("strict_space", False)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _snapshot(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.snapshot(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    scope=str(args.get("scope") or "only_within_viewport"),
                    root=str(args.get("root") or ""),
                    offset=int(args.get("offset", 0) or 0),
                    max_chars=int(args.get("max_chars", 0) or 0),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _inspect_dom(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.inspect_dom(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    query=str(args.get("query") or ""),
                    root_selector=str(args.get("root_selector") or ""),
                    only_visible=bool(args.get("only_visible", True)),
                    only_in_viewport=bool(args.get("only_in_viewport", False)),
                    include_inputs=bool(args.get("include_inputs", True)),
                    include_links=bool(args.get("include_links", True)),
                    include_pointer_elements=bool(args.get("include_pointer_elements", True)),
                    include_html_snippet=bool(args.get("include_html_snippet", False)),
                    offset=int(args.get("offset", 0) or 0),
                    limit=int(args.get("limit", 40) or 40),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _act(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.act(
                    str(args.get("action") or ""),
                    target=str(args.get("target") or ""),
                    value=str(args.get("value") or ""),
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    wait_selector=str(args.get("wait_selector") or ""),
                    wait_url=str(args.get("wait_url") or ""),
                    snapshot_after=bool(args.get("snapshot_after", True)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _spaces(_args: dict[str, Any]) -> str:
        try:
            return _dump(await svc.list_spaces())
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _import_profile(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.import_profile(
                    browser=str(args.get("browser") or "chrome"),
                    profile=str(args.get("profile") or "Default"),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _finish(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.finish_space(
                    space=str(args.get("space") or "xiaovox"),
                    keep_pages=str(args.get("keep_pages") or ""),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _focus_space(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.focus_space(
                    str(args.get("space") or ""),
                    page_label=str(args.get("page_label") or ""),
                    snapshot=bool(args.get("snapshot", True)),
                    bring_to_front=bool(args.get("bring_to_front", True)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _close_space(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.close_space(
                    str(args.get("space") or ""),
                    confirm_close_user_tabs=bool(args.get("confirm_close_user_tabs", False)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _screenshot(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.screenshot(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    filename=str(args.get("filename") or ""),
                    full_page=bool(args.get("full_page", False)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _run_script(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.run_script(
                    str(args.get("script") or ""),
                    timeout_seconds=int(args.get("timeout_seconds", 45) or 45),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _guide(args: dict[str, Any]) -> str:
        try:
            return _dump(await svc.guide(str(args.get("section") or "")))
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _batch(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.batch(
                    args.get("steps") or "[]",
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    snapshot_after=bool(args.get("snapshot_after", True)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _sync_accounts(args: dict[str, Any]) -> str:
        mode = str(args.get("mode") or "refresh").strip().lower()
        if mode not in ("refresh", "import_all", "status"):
            return _dump({"status": "error", "message": "mode harus salah satu dari: refresh | import_all | status."})
        try:
            from src.desktop_app.worker import get_live_worker, resolve_worker_data_dir, worker_api_call

            live = get_live_worker(resolve_worker_data_dir({}))
            if live is not None:
                if mode == "status":
                    res = worker_api_call(live, "GET", "/api/ego/sync-status", timeout=5.0)
                else:
                    res = worker_api_call(live, "POST", "/api/ego/sync-accounts", {"mode": mode}, timeout=5.0)
                return _dump({"status": "success", "synced_with_desktop": True, **(res if isinstance(res, dict) else {})})
        except Exception:
            pass
        # Headless fallback when Desktop Worker is not active
        try:
            prof = await svc.list_profiles()
            if mode == "import_all":
                missing = [p for p in (prof.get("chrome_profiles") or []) if p.get("email") and not p.get("imported")]
                ok_cnt, fail_cnt, errs = 0, 0, []
                for cp in missing:
                    r = await svc.import_profile(browser=str(cp.get("browser") or "chrome"), profile=str(cp.get("id") or "Default"))
                    if r.get("status") == "success":
                        ok_cnt += 1
                    else:
                        fail_cnt += 1
                        errs.append(f"{cp.get('email')}: {str(r.get('message') or 'gagal')[:80]}")
                return _dump({"status": "success", "synced_with_desktop": False, "imported_count": ok_cnt, "failed_count": fail_cnt, "errors": errs})
            return _dump({
                "status": "success",
                "synced_with_desktop": False,
                "ego_profiles": len(prof.get("profiles") or []),
                "missing_chrome_profiles": len([p for p in (prof.get("chrome_profiles") or []) if p.get("email") and not p.get("imported")]),
            })
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _history_insights(args: dict[str, Any]) -> str:
        import asyncio

        try:
            mem = svc._get_memory()
            return _dump(
                await asyncio.to_thread(
                    mem.get_site_account_insights_sync,
                    str(args.get("query") or ""),
                    include_chrome=bool(args.get("include_chrome", True)),
                    limit=int(args.get("limit", 15) or 15),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _accounts(args: dict[str, Any]) -> str:
        try:
            refresh = bool(args.get("refresh_profiles", True))
            return _dump(await svc.list_registered_accounts(refresh_profiles=refresh))
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _read_text(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.read_text(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    limit=int(args.get("limit", 8000) or 8000),
                    offset=int(args.get("offset", 0) or 0),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _extract(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.extract(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    what=str(args.get("what") or "links"),
                    query=str(args.get("query") or ""),
                    limit=int(args.get("limit", 40) or 40),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _wait_for(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.wait_for(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    text=str(args.get("text") or ""),
                    selector=str(args.get("selector") or ""),
                    url=str(args.get("url") or ""),
                    timeout_ms=int(args.get("timeout_ms", 10000) or 10000),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _click(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.click(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    target=str(args.get("target") or ""),
                    text=str(args.get("text") or ""),
                    role=str(args.get("role") or ""),
                    exact=bool(args.get("exact", False)),
                    timeout_ms=int(args.get("timeout_ms", 8000) or 8000),
                    snapshot_after=bool(args.get("snapshot_after", True)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _dialog(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.dialog(
                    action=str(args.get("action") or "accept"),
                    prompt_text=str(args.get("prompt_text") or ""),
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _upload_file(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.upload_file(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    target=str(args.get("target") or ""),
                    path=str(args.get("path") or ""),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _download(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.download(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    target=str(args.get("target") or ""),
                    filename=str(args.get("filename") or ""),
                    timeout_ms=int(args.get("timeout_ms", 30000) or 30000),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _tabs(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.tabs(
                    action=str(args.get("action") or "list"),
                    space=str(args.get("space") or "xiaovox"),
                    tab_label=str(args.get("tab_label") or ""),
                    url=str(args.get("url") or ""),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _state(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.state(
                    space=str(args.get("space") or ""),
                    page_label=str(args.get("page_label") or ""),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _session_check(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.session_check(
                    space=str(args.get("space") or ""),
                    page_label=str(args.get("page_label") or ""),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _google_login(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.google_login(
                    url=str(args.get("url") or ""),
                    account=str(args.get("account") or ""),
                    space=str(args.get("space") or ""),
                    page_label=str(args.get("page_label") or "p1"),
                    nd_id=str(args.get("nd_id") or ""),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _secure_login(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.secure_login(
                    nd_id=str(args.get("nd_id") or ""),
                    url=str(args.get("url") or ""),
                    account=str(args.get("account") or ""),
                    space=str(args.get("space") or ""),
                    page_label=str(args.get("page_label") or "p1"),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _dismiss_notifications(args: dict[str, Any]) -> str:
        try:
            return _dump(
                await svc.dismiss_notifications(
                    space=str(args.get("space") or "xiaovox"),
                    page_label=str(args.get("page_label") or "p1"),
                    close_popup_tabs=bool(args.get("close_popup_tabs", False)),
                    suppress_permissions=bool(args.get("suppress_permissions", True)),
                    native_ui=bool(args.get("native_ui", True)),
                )
            )
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    async def _account_for(args: dict[str, Any]) -> str:
        try:
            return _dump(await svc.account_for(str(args.get("target") or args.get("domain") or "")))
        except Exception as exc:
            return _dump({"status": "error", "message": str(exc)})

    tools = [
        McpTool(
            "ego.find",
            "Fuzzy-search a website URL by nickname/title (e.g. 'Simbar' -> SIMBA, 'Edlink') across saved skills, learned memory, and Ego Lite history/bookmarks.",
            PropertyList(
                [
                    Property("query", PropertyType.STRING),
                    Property(
                        "limit",
                        PropertyType.INTEGER,
                        default_value=5,
                        min_value=1,
                        max_value=15,
                    ),
                ]
            ),
            _find,
        ),
        McpTool(
            "ego.open",
            "Start here for web tasks (Ego Lite only): opens URL or nickname (auto-resolves 'Simbar'->SIMBA), FIRST checks if a matching tab is already open across spaces and focuses it without reloading (reuse_existing=true), brings the space & Ego Lite window to foreground (bring_to_front=true), records visit, and returns compact @ref snapshot. Pass strict_space=true with the node's configured space so Ego Lite stays strictly inside that space without creating a new space or wandering into others. Pass account='label atau email' to force a registered Google account (from ego.accounts) — it opens in that account's dedicated space with its Ego Lite profile. Never bypass CAPTCHA/OTP/payment — hand off to user.",
            PropertyList(
                [
                    Property("url", PropertyType.STRING),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("account", PropertyType.STRING, default_value=""),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("new_tab", PropertyType.BOOLEAN, default_value=False),
                    Property("reuse_existing", PropertyType.BOOLEAN, default_value=True),
                    Property("bring_to_front", PropertyType.BOOLEAN, default_value=True),
                    Property("snapshot_scope", PropertyType.STRING, default_value="only_within_viewport"),
                    Property("strict_space", PropertyType.BOOLEAN, default_value=False),
                ]
            ),
            _open,
        ),
        McpTool(
            "ego.snapshot",
            "Read interactive elements (@ref, roles, text) of an Ego Lite page with offset pagination. scope: only_within_viewport | full_page | subtree (with root='@12' for iframes). For tiny icon buttons, onclick divs, Shadow DOM, or exact HTML/CSS selectors, use ego.inspect_dom.",
            PropertyList(
                [
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("scope", PropertyType.STRING, default_value="only_within_viewport"),
                    Property("root", PropertyType.STRING, default_value=""),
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
                        default_value=0,
                        min_value=0,
                        max_value=24000,
                    ),
                ]
            ),
            _snapshot,
        ),
        McpTool(
            "ego.inspect_dom",
            "Deep HTML/JS DOM inspector exposing ALL interactive elements on a page — including tiny SVG/icon-only buttons, custom onclick/pointer divs, open Shadow DOM, same-origin iframes (and lists cross-origin iframes), hidden elements (only_visible=false), unique CSS selectors for ego.act(target='css=...'), states, bounds, and optional outerHTML snippets — with filter (query/root_selector) and offset/limit pagination so nothing is silently truncated.",
            PropertyList(
                [
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("query", PropertyType.STRING, default_value=""),
                    Property("root_selector", PropertyType.STRING, default_value=""),
                    Property("only_visible", PropertyType.BOOLEAN, default_value=True),
                    Property("only_in_viewport", PropertyType.BOOLEAN, default_value=False),
                    Property("include_inputs", PropertyType.BOOLEAN, default_value=True),
                    Property("include_links", PropertyType.BOOLEAN, default_value=True),
                    Property("include_pointer_elements", PropertyType.BOOLEAN, default_value=True),
                    Property("include_html_snippet", PropertyType.BOOLEAN, default_value=False),
                    Property(
                        "offset",
                        PropertyType.INTEGER,
                        default_value=0,
                        min_value=0,
                        max_value=100000,
                    ),
                    Property(
                        "limit",
                        PropertyType.INTEGER,
                        default_value=40,
                        min_value=1,
                        max_value=200,
                    ),
                ]
            ),
            _inspect_dom,
        ),
        McpTool(
            "ego.act",
            "Perform one action on Ego Lite and return compact updated snapshot (or fresh refs on error). action: click|dblclick|hover|fill|select|press|paste|scroll|eval|back|forward|reload. target accepts @ref, text=..., css=..., loc=role:..., xpath=.... Use ego.inspect_dom to find exact CSS selectors for tiny icon buttons or hidden/custom elements. Always use ego.act(action='scroll') — NEVER desktop.scroll — to scroll an Ego Lite page. Prefer ego.batch for 2+ steps.",
            PropertyList(
                [
                    Property("action", PropertyType.STRING),
                    Property("target", PropertyType.STRING, default_value=""),
                    Property("value", PropertyType.STRING, default_value=""),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("wait_selector", PropertyType.STRING, default_value=""),
                    Property("wait_url", PropertyType.STRING, default_value=""),
                    Property("snapshot_after", PropertyType.BOOLEAN, default_value=True),
                ]
            ),
            _act,
        ),
        McpTool(
            "ego.batch",
            "Run 2-15 browser steps in ONE fast call (e.g. fill + fill + click + press). steps: JSON array of {action, target?, value?, wait_selector?, wait_url?}.",
            PropertyList(
                [
                    Property("steps", PropertyType.STRING),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("snapshot_after", PropertyType.BOOLEAN, default_value=True),
                ]
            ),
            _batch,
        ),
        McpTool(
            "ego.spaces",
            "List open Ego Lite TaskSpaces with 1-based index (#1, #2...), numeric id, name, tab titles, and importable Chrome/Edge/Brave profiles.",
            PropertyList(),
            _spaces,
        ),
        McpTool(
            "ego.focus_space",
            "Select and bring an Ego Lite TaskSpace (by name, numeric id, or '#1' 1-based index from ego.spaces) and its active tab to the front of the screen.",
            PropertyList(
                [
                    Property("space", PropertyType.STRING),
                    Property("page_label", PropertyType.STRING, default_value=""),
                    Property("snapshot", PropertyType.BOOLEAN, default_value=True),
                    Property("bring_to_front", PropertyType.BOOLEAN, default_value=True),
                ]
            ),
            _focus_space,
        ),
        McpTool(
            "ego.close_space",
            "Close an Ego Lite TaskSpace (by name, numeric id, or '#1' 1-based index). Human-in-the-loop safety: if it is a user space or holds user tabs, returns confirmation_required unless confirm_close_user_tabs=true after explicit user approval.",
            PropertyList(
                [
                    Property("space", PropertyType.STRING),
                    Property("confirm_close_user_tabs", PropertyType.BOOLEAN, default_value=False),
                ]
            ),
            _close_space,
        ),
        McpTool(
            "ego.screenshot",
            "Capture a PNG screenshot of an Ego Lite page into Documents/XiaoDesk/Output/Screenshots/ (useful as proof/evidence before sending to WhatsApp or asking user confirmation).",
            PropertyList(
                [
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("filename", PropertyType.STRING, default_value=""),
                    Property("full_page", PropertyType.BOOLEAN, default_value=False),
                ]
            ),
            _screenshot,
        ),
        McpTool(
            "ego.import_profile",
            "Import cookies, logins, and bookmarks from Chrome, Edge, or Brave into Ego Lite (browser: chrome|edge|brave).",
            PropertyList(
                [
                    Property("browser", PropertyType.STRING, default_value="chrome"),
                    Property("profile", PropertyType.STRING, default_value="Default"),
                ]
            ),
            _import_profile,
        ),
        McpTool(
            "ego.sync_accounts",
            "Auto-sync/refresh Google accounts between Chrome/Edge and Ego Lite in the background, synced live with the % progress bar in XiaoDesk Desktop! mode: 'refresh' (fast scan) | 'import_all' (import all missing Chrome/Edge Google accounts into Ego Lite with live %) | 'status' (check current % progress & errors).",
            PropertyList([Property("mode", PropertyType.STRING, default_value="refresh")]),
            _sync_accounts,
        ),
        McpTool(
            "ego.read_text",
            "Read clean visible page text (paginated: limit/offset) — cheaper and clearer than a huge ARIA snapshot. Use this to read task lists, notes, or article content.",
            PropertyList(
                [
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("limit", PropertyType.INTEGER, default_value=8000, min_value=200, max_value=40000),
                    Property("offset", PropertyType.INTEGER, default_value=0, min_value=0),
                ]
            ),
            _read_text,
        ),
        McpTool(
            "ego.extract",
            "Extract structured data from the page: what='links'|'tables'|'list'|'headings'|'inputs'|'all' with optional 'query' filter. Use this to count tasks (tables/list_items) instead of manually scanning snapshot lines.",
            PropertyList(
                [
                    Property("what", PropertyType.STRING, default_value="links"),
                    Property("query", PropertyType.STRING, default_value=""),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("limit", PropertyType.INTEGER, default_value=40, min_value=1, max_value=200),
                ]
            ),
            _extract,
        ),
        McpTool(
            "ego.wait_for",
            "Wait until specific text appears, a selector exists, or URL matches (timeout_ms up to 60000) — e.g. wait for Gemini answer or post-login redirect. Returns matched/timed_out.",
            PropertyList(
                [
                    Property("text", PropertyType.STRING, default_value=""),
                    Property("selector", PropertyType.STRING, default_value=""),
                    Property("url", PropertyType.STRING, default_value=""),
                    Property("timeout_ms", PropertyType.INTEGER, default_value=10000, min_value=500, max_value=60000),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                ]
            ),
            _wait_for,
        ),
        McpTool(
            "ego.click",
            "Smart click that survives stale refs/overlays: finds button/link by text or role (e.g. text='Tugas', role='link') or css target, scrolls into view, clicks via JS, retries until timeout, and returns a fresh snapshot. PREFER this over ego.act(click) for normal UI clicks.",
            PropertyList(
                [
                    Property("text", PropertyType.STRING, default_value=""),
                    Property("role", PropertyType.STRING, default_value=""),
                    Property("target", PropertyType.STRING, default_value=""),
                    Property("exact", PropertyType.BOOLEAN, default_value=False),
                    Property("timeout_ms", PropertyType.INTEGER, default_value=8000, min_value=500, max_value=30000),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("snapshot_after", PropertyType.BOOLEAN, default_value=True),
                ]
            ),
            _click,
        ),
        McpTool(
            "ego.dialog",
            "Accept or dismiss an open JavaScript alert/confirm/prompt dialog (action='accept'|'dismiss', optional prompt_text) — fixes hung renderers blocked by a dialog.",
            PropertyList(
                [
                    Property("action", PropertyType.STRING, default_value="accept"),
                    Property("prompt_text", PropertyType.STRING, default_value=""),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                ]
            ),
            _dialog,
        ),
        McpTool(
            "ego.upload_file",
            "Upload a local file into the page's file input (default 'input[type=file]', or pass target css selector). Use for uploading PDF/tugas to Gemini etc.",
            PropertyList(
                [
                    Property("path", PropertyType.STRING),
                    Property("target", PropertyType.STRING, default_value=""),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                ]
            ),
            _upload_file,
        ),
        McpTool(
            "ego.download",
            "Click a selector that triggers a download and save the file into Documents/XiaoDesk/Output/Downloads/.",
            PropertyList(
                [
                    Property("target", PropertyType.STRING),
                    Property("filename", PropertyType.STRING, default_value=""),
                    Property("timeout_ms", PropertyType.INTEGER, default_value=30000, min_value=1000, max_value=120000),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                ]
            ),
            _download,
        ),
        McpTool(
            "ego.tabs",
            "Manage tabs inside an Ego Lite space: action='list'|'new'|'switch'|'close' (tab_label like 'p1', optional url for new).",
            PropertyList(
                [
                    Property("action", PropertyType.STRING, default_value="list"),
                    Property("tab_label", PropertyType.STRING, default_value=""),
                    Property("url", PropertyType.STRING, default_value=""),
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                ]
            ),
            _tabs,
        ),
        McpTool(
            "ego.state",
            "Lightweight context summary: active space, page_label, url, title, tabs/pages list (no full snapshot). Call this to re-orient after reconnect.",
            PropertyList(
                [
                    Property("space", PropertyType.STRING, default_value=""),
                    Property("page_label", PropertyType.STRING, default_value=""),
                ]
            ),
            _state,
        ),
        McpTool(
            "ego.session_check",
            "Check if the current tab is logged in, sitting on a login wall (needs_login), or CAPTCHA-blocked. Use before/after any login step.",
            PropertyList(
                [
                    Property("space", PropertyType.STRING, default_value=""),
                    Property("page_label", PropertyType.STRING, default_value=""),
                ]
            ),
            _session_check,
        ),
        McpTool(
            "ego.google_login",
            "Sign in with Google or saved node credentials: opens/inspects page in Ego space, clicks 'Masuk dengan Google' or account chooser, selects email, securely injects hidden DPAPI node password (via nd_id) if saved — NEVER exposes passwords to AI/logs, and stops cleanly on OTP/CAPTCHA.",
            PropertyList(
                [
                    Property("url", PropertyType.STRING, default_value=""),
                    Property("account", PropertyType.STRING, default_value=""),
                    Property("space", PropertyType.STRING, default_value=""),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("nd_id", PropertyType.STRING, default_value=""),
                ]
            ),
            _google_login,
        ),
        McpTool(
            "ego.secure_login",
            "Secret-hiding autonomous login tool for Browser/URL nodes: passes ONLY nd_id/account (NEVER plaintext password), chooses the node's Google account or fills email + hidden DPAPI-encrypted password safely in Ego Lite, and verifies session. Stops for CAPTCHA/2FA.",
            PropertyList(
                [
                    Property("nd_id", PropertyType.STRING, default_value=""),
                    Property("url", PropertyType.STRING, default_value=""),
                    Property("account", PropertyType.STRING, default_value=""),
                    Property("space", PropertyType.STRING, default_value=""),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                ]
            ),
            _secure_login,
        ),
        McpTool(
            "ego.dismiss_notifications",
            "Dismiss annoying browser notifications, native permission/save-password bubbles (Allow/Block/Translate/Save password), JavaScript alert/confirm dialogs, DOM cookie/app/promo popups, pointer-blocking overlays, and optional popup tabs — while preserving CAPTCHA and Login walls.",
            PropertyList(
                [
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("page_label", PropertyType.STRING, default_value="p1"),
                    Property("close_popup_tabs", PropertyType.BOOLEAN, default_value=False),
                    Property("suppress_permissions", PropertyType.BOOLEAN, default_value=True),
                    Property("native_ui", PropertyType.BOOLEAN, default_value=True),
                ]
            ),
            _dismiss_notifications,
        ),
        McpTool(
            "ego.account_for",
            "Look up which registered Google account is learned for a domain/URL (auto-learned from previous successful opens/logins). Use before opening a site.",
            PropertyList(
                [
                    Property("target", PropertyType.STRING),
                    Property("domain", PropertyType.STRING, default_value=""),
                ]
            ),
            _account_for,
        ),
        McpTool(
            "ego.accounts",
            "List Google accounts registered in XiaoDesk (label, email, Ego Lite profile id, default flag, dedicated space name) and whether each has a ready Ego Lite profile. CALL THIS before any Google login or when the user mentions an account, then open the site with ego.open(url=..., account='label/email') so you never guess the wrong Google account.",
            PropertyList([Property("refresh_profiles", PropertyType.BOOLEAN, default_value=True)]),
            _accounts,
        ),
        McpTool(
            "ego.history_insights",
            "Read safe browser History metadata (NO cookies/passwords/query tokens) showing most-visited websites AND which Ego Lite / Chrome profile + Google email is most frequently used for each site! Use before logging in to pick the right Google account automatically.",
            PropertyList(
                [
                    Property("query", PropertyType.STRING, default_value=""),
                    Property("include_chrome", PropertyType.BOOLEAN, default_value=True),
                    Property("limit", PropertyType.INTEGER, default_value=15, min_value=1, max_value=40),
                ]
            ),
            _history_insights,
        ),
        McpTool(
            "ego.finish",
            "Finish an Ego Lite TaskSpace when done (closes agent tabs unless listed in comma-separated keep_pages like 'p1').",
            PropertyList(
                [
                    Property("space", PropertyType.STRING, default_value="xiaovox"),
                    Property("keep_pages", PropertyType.STRING, default_value=""),
                ]
            ),
            _finish,
        ),
        McpTool(
            "ego.run_script",
            "Execute a multi-step Ego Lite JavaScript script directly via ego-browser Node runtime (for complex loops, uploads, downloads, page.fetch, or page.cdp). Call ego.guide first if unsure about syntax.",
            PropertyList(
                [
                    Property("script", PropertyType.STRING),
                    Property(
                        "timeout_seconds",
                        PropertyType.INTEGER,
                        default_value=45,
                        min_value=5,
                        max_value=300,
                    ),
                ]
            ),
            _run_script,
        ),
        McpTool(
            "ego.guide",
            "Read the official Ego Lite (ego-browser) JavaScript API guide (optionally filtered by section like 'selector', 'download', 'upload', 'cdp').",
            PropertyList([Property("section", PropertyType.STRING, default_value="")]),
            _guide,
        ),
    ]

    for tool in tools:
        add_tool(tool)
    logger.info("已注册 %d 个 Ego Lite 浏览器 MCP 工具 (ego.*)", len(tools))
    return svc
