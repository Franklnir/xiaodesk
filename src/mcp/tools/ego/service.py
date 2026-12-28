"""Bridge between xiaovox MCP server and ego-browser (Ego Lite) Node runtime."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.logging import get_logger

logger = get_logger()

_SUBPROCESS_KW = (
    {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
)
_MARKER = "__XIAOVOX_EGO_RESULT__:"
_DEFAULT_SPACE = "xiaovox"
_MAX_OUTPUT_CHARS = 16000
_COMPACT_SNAPSHOT_CHARS = 5000
_FULL_SNAPSHOT_CHARS = 10000
_MAX_SNAPSHOT_CHARS = 24000
_MAX_INSPECT_RESPONSE_CHARS = 22000
_MAX_ROOT_HTML_CHARS = 6000
_INTERACTIVE_LINE_HINTS = (
    "@",
    "ref=",
    "button",
    "link",
    "textbox",
    "searchbox",
    "combobox",
    "checkbox",
    "radio",
    "menuitem",
    "heading",
    "tab ",
    "switch",
    "slider",
    "option",
)


def _compact_snapshot_paged(
    snapshot: str,
    *,
    max_chars: int = _COMPACT_SNAPSHOT_CHARS,
    offset: int = 0,
) -> dict[str, Any]:
    """Compact accessibility snapshot with deterministic pagination instead of silent truncation."""
    text = (snapshot or "").strip()
    if not text:
        return {
            "snapshot": "",
            "snapshot_total_chars": 0,
            "snapshot_offset": 0,
            "snapshot_has_more": False,
            "snapshot_next_offset": None,
        }

    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    joined_all = "\n".join(lines)
    safe_offset = max(0, int(offset or 0))
    safe_limit = max(200, min(int(max_chars or _COMPACT_SNAPSHOT_CHARS), _MAX_SNAPSHOT_CHARS))

    if safe_offset == 0 and len(joined_all) <= safe_limit:
        return {
            "snapshot": joined_all,
            "snapshot_total_chars": len(joined_all),
            "snapshot_offset": 0,
            "snapshot_has_more": False,
            "snapshot_next_offset": None,
        }

    kept: list[str] = []
    for idx, line in enumerate(lines):
        low = line.strip().lower()
        is_header = idx < 2 or low.startswith("[p")
        is_interactive = any(tok in low for tok in _INTERACTIVE_LINE_HINTS)
        has_quoted_text = '"' in line and len(low) <= 180
        is_container_only = low in (
            "root",
            "generic",
            "group",
            "none",
            "presentation",
            "region",
            "banner",
            "main",
            "navigation",
            "contentinfo",
            "list",
            "listitem",
        )
        if is_header or is_interactive or (has_quoted_text and not is_container_only):
            kept.append(line)

    full_text = "\n".join(kept if kept else lines)
    total = len(full_text)
    if safe_offset >= total:
        return {
            "snapshot": "",
            "snapshot_total_chars": total,
            "snapshot_offset": safe_offset,
            "snapshot_has_more": False,
            "snapshot_next_offset": None,
        }

    end = min(total, safe_offset + safe_limit)
    # Try to avoid cutting mid-line when paginating.
    if end < total:
        nl = full_text.rfind("\n", safe_offset + 1, end)
        if nl > safe_offset:
            end = nl
    chunk = full_text[safe_offset:end]
    has_more = end < total
    next_offset = end if has_more else None
    if has_more:
        # Advance past leading newline so the next chunk starts cleanly.
        while next_offset < total and full_text[next_offset] == "\n":
            next_offset += 1
        if next_offset >= total:
            has_more = False
            next_offset = None
    if has_more and next_offset is not None:
        chunk += (
            f"\n... [showing chars {safe_offset}-{end} of {total}; "
            f"call ego.snapshot(offset={next_offset}) for more, or ego.inspect_dom(query=...) for full HTML/DOM buttons]"
        )
    return {
        "snapshot": chunk,
        "snapshot_total_chars": total,
        "snapshot_offset": safe_offset,
        "snapshot_has_more": has_more,
        "snapshot_next_offset": next_offset,
    }


def _compact_snapshot(
    snapshot: str,
    *,
    max_chars: int = _COMPACT_SNAPSHOT_CHARS,
    offset: int = 0,
) -> str:
    """Keep interactive @ref elements, headings, and text compact with optional offset paging."""
    return str(
        _compact_snapshot_paged(snapshot, max_chars=max_chars, offset=offset)["snapshot"]
    )


def _apply_snapshot_paging(
    res: dict[str, Any],
    *,
    max_chars: int = _COMPACT_SNAPSHOT_CHARS,
    offset: int = 0,
) -> dict[str, Any]:
    if isinstance(res.get("snapshot"), str):
        paged = _compact_snapshot_paged(res["snapshot"], max_chars=max_chars, offset=offset)
        res["snapshot"] = paged["snapshot"]
        if paged["snapshot_has_more"] or offset > 0:
            res["snapshot_total_chars"] = paged["snapshot_total_chars"]
            res["snapshot_offset"] = paged["snapshot_offset"]
            res["snapshot_has_more"] = paged["snapshot_has_more"]
            res["snapshot_next_offset"] = paged["snapshot_next_offset"]
    return res


_INSPECT_DOM_FN_JS = r"""(opts) => {
  const INTERACTIVE_TAGS = new Set(['button', 'a', 'input', 'select', 'textarea', 'summary', 'details', 'option', 'area']);
  const INTERACTIVE_ROLES = new Set([
    'button', 'link', 'tab', 'menuitem', 'menuitemcheckbox', 'menuitemradio',
    'checkbox', 'radio', 'switch', 'combobox', 'listbox', 'option',
    'slider', 'textbox', 'searchbox', 'spinbutton', 'treeitem', 'gridcell'
  ]);
  const SKIP_POINTER_TAGS = new Set(['html', 'body', 'main', 'section', 'article', 'header', 'footer', 'nav', 'form', 'table', 'tbody', 'thead', 'tr', 'ul', 'ol', 'script', 'style', 'noscript', 'meta', 'head', 'svg', 'path', 'g', 'circle', 'rect', 'line', 'polygon', 'polyline', 'use', 'defs']);
  const ATTRS_HINT = ['onclick', 'data-testid', 'data-test', 'data-cy', 'data-action', 'aria-haspopup', 'aria-expanded', 'aria-controls', 'aria-pressed', 'aria-checked'];

  const clean = (s, maxLen = 140) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, maxLen);
  const escAttr = (s) => String(s || '').replace(/\\/g, '\\\\').replace(/"/g, '\\"');
  const escIdent = (s) => {
    try {
      if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') return CSS.escape(String(s));
    } catch (_) {}
    return String(s).replace(/[^a-zA-Z0-9_-]/g, (ch) => '\\' + ch);
  };

  const isUnique = (root, sel) => {
    if (!root || !sel) return false;
    try {
      return root.querySelectorAll(sel).length === 1;
    } catch (_) {
      return false;
    }
  };

  const buildSelector = (el, root) => {
    if (!el || !el.tagName) return '';
    const tag = el.tagName.toLowerCase();
    if (el.id) {
      const byId = '#' + escIdent(el.id);
      if (isUnique(root, byId)) return byId;
    }
    for (const attr of ['data-testid', 'data-test', 'data-cy', 'data-action', 'name', 'aria-label', 'title', 'href']) {
      const val = el.getAttribute && el.getAttribute(attr);
      if (val && val.length <= 80 && !/\n/.test(val)) {
        const cand = `${tag}[${attr}="${escAttr(val)}"]`;
        if (isUnique(root, cand)) return cand;
      }
    }
    const parts = [];
    let cur = el;
    let depth = 0;
    while (cur && cur.nodeType === 1 && depth < 7) {
      const cTag = cur.tagName.toLowerCase();
      if (cur.id) {
        const idSel = '#' + escIdent(cur.id);
        if (isUnique(root, idSel)) {
          parts.unshift(idSel);
          break;
        }
      }
      let seg = cTag;
      const parent = cur.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter((ch) => ch.tagName === cur.tagName);
        if (same.length > 1) {
          seg += `:nth-of-type(${same.indexOf(cur) + 1})`;
        }
      }
      parts.unshift(seg);
      const joined = parts.join(' > ');
      if (isUnique(root, joined)) return joined.slice(0, 240);
      cur = parent;
      depth += 1;
    }
    return parts.join(' > ').slice(0, 240);
  };

  const isVisibleEl = (el, win) => {
    try {
      if (el.hidden || el.getAttribute('aria-hidden') === 'true') return false;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return false;
      const st = win.getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) return false;
      return true;
    } catch (_) {
      return false;
    }
  };

  const inViewportRect = (rect, win) => {
    const vw = win.innerWidth || document.documentElement.clientWidth || 0;
    const vh = win.innerHeight || document.documentElement.clientHeight || 0;
    return rect.right > 0 && rect.bottom > 0 && rect.left < vw && rect.top < vh;
  };

  const labelFromLabelledBy = (el, doc) => {
    const ids = (el.getAttribute('aria-labelledby') || '').trim();
    if (!ids) return '';
    return ids.split(/\s+/).map((id) => {
      const ref = doc.getElementById ? doc.getElementById(id) : null;
      return ref ? (ref.innerText || ref.textContent || '') : '';
    }).join(' ');
  };

  const resolveLabel = (el, doc) => {
    const tag = el.tagName.toLowerCase();
    const aria = el.getAttribute('aria-label') || '';
    const labelledBy = labelFromLabelledBy(el, doc);
    const title = el.getAttribute('title') || el.getAttribute('data-tooltip') || el.getAttribute('data-original-title') || '';
    const placeholder = el.getAttribute('placeholder') || '';
    const alt = el.getAttribute('alt') || '';
    let assocLabel = '';
    if (el.id && doc.querySelector) {
      try {
        const lbl = doc.querySelector(`label[for="${escAttr(el.id)}"]`);
        if (lbl) assocLabel = lbl.innerText || lbl.textContent || '';
      } catch (_) {}
    }
    const imgAlt = el.querySelector && el.querySelector('img[alt]') ? (el.querySelector('img[alt]').getAttribute('alt') || '') : '';
    const svgTitle = el.querySelector && el.querySelector('svg title') ? (el.querySelector('svg title').textContent || '') : '';
    const ownText = (tag === 'input' || tag === 'textarea' || tag === 'select')
      ? (el.getAttribute('value') && ['button', 'submit', 'reset'].includes((el.getAttribute('type') || '').toLowerCase()) ? el.getAttribute('value') : '')
      : (el.innerText || el.textContent || '');
    const picked = clean(aria || labelledBy || title || assocLabel || placeholder || alt || imgAlt || svgTitle || ownText, 140);
    if (picked) return picked;
    const testId = el.getAttribute('data-testid') || el.getAttribute('data-action') || el.getAttribute('name') || el.id || '';
    if (testId) return clean(`[${testId}]`, 100);
    const svg = el.querySelector && el.querySelector('svg');
    if (svg) {
      const svgCls = typeof svg.className === 'string' ? svg.className : (svg.className && svg.className.baseVal) || '';
      const hint = clean(svg.getAttribute('data-icon') || svg.getAttribute('aria-label') || svgCls || '', 60);
      if (hint) return `[icon:${hint}]`;
      return '[icon:svg]';
    }
    const iconEl = el.querySelector && el.querySelector('i[class]');
    if (iconEl) {
      const cls = clean(iconEl.getAttribute('class') || '', 60);
      if (cls) return `[icon:${cls}]`;
    }
    return '';
  };

  const hasExplicitInteractiveSignal = (el, tag, role, win) => {
    if (INTERACTIVE_TAGS.has(tag)) {
      if (tag === 'input' && (el.getAttribute('type') || '').toLowerCase() === 'hidden') return false;
      if (tag === 'a' && !el.hasAttribute('href') && !el.hasAttribute('onclick') && role !== 'link' && role !== 'button') return false;
      return true;
    }
    if (role && INTERACTIVE_ROLES.has(role)) return true;
    if (el.getAttribute('contenteditable') === '' || el.getAttribute('contenteditable') === 'true') return true;
    for (const a of ATTRS_HINT) {
      if (el.hasAttribute(a)) return true;
    }
    const tabIndexAttr = el.getAttribute('tabindex');
    if (tabIndexAttr !== null && Number(tabIndexAttr) >= 0) return true;
    if (opts.includePointerElements && !SKIP_POINTER_TAGS.has(tag)) {
      try {
        if (win.getComputedStyle(el).cursor === 'pointer') {
          const hasInteractiveChild = el.querySelector && el.querySelector('a[href],button,input,select,textarea,[role="button"],[role="link"],[onclick]');
          if (hasInteractiveChild) return false;
          const rect = el.getBoundingClientRect();
          if (rect.width > 0 && rect.height > 0 && rect.width * rect.height < 400000) {
            return true;
          }
        }
      } catch (_) {}
    }
    return false;
  };

  const collectStates = (el, tag) => {
    const states = [];
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') states.push('disabled');
    if (el.checked || el.getAttribute('aria-checked') === 'true') states.push('checked');
    const exp = el.getAttribute('aria-expanded');
    if (exp === 'true') states.push('expanded');
    if (exp === 'false') states.push('collapsed');
    if (el.selected || el.getAttribute('aria-selected') === 'true') states.push('selected');
    if (el.getAttribute('aria-pressed') === 'true') states.push('pressed');
    if (el.readOnly) states.push('readonly');
    if (el.required) states.push('required');
    if (tag === 'details' && el.open) states.push('open');
    return states;
  };

  let rootEl = document;
  if (opts.rootSelector) {
    rootEl = document.querySelector(opts.rootSelector);
    if (!rootEl) {
      return {
        status: 'error',
        message: `root_selector tidak ditemukan: ${opts.rootSelector}`,
      };
    }
  }

  const results = [];
  const crossOriginIframes = [];
  let shadowRootsScanned = 0;
  let sameOriginIframesScanned = 0;
  const seen = new Set();

  const walkRoot = (container, doc, win, frameLabel, frameSelector, shadowHosts, includeContainerSelf) => {
    let nodes = [];
    try {
      nodes = Array.from(container.querySelectorAll('*'));
    } catch (_) {
      return;
    }
    if (includeContainerSelf && container && container.nodeType === 1) {
      nodes.unshift(container);
    }
    for (const el of nodes) {
      if (seen.has(el)) continue;
      seen.add(el);
      const tag = el.tagName ? el.tagName.toLowerCase() : '';
      if (!tag) continue;

      if (tag === 'iframe' || tag === 'frame') {
        const src = el.getAttribute('src') || '';
        const name = el.getAttribute('name') || '';
        const title = el.getAttribute('title') || '';
        const fSel = buildSelector(el, container === rootEl && includeContainerSelf ? doc : container);
        let canAccess = false;
        try {
          if (el.contentDocument && el.contentWindow) {
            canAccess = true;
            sameOriginIframesScanned += 1;
            walkRoot(el.contentDocument, el.contentDocument, el.contentWindow, `iframe[${sameOriginIframesScanned - 1}]`, fSel, [], false);
          }
        } catch (_) {
          canAccess = false;
        }
        if (!canAccess) {
          const r = el.getBoundingClientRect();
          crossOriginIframes.push({
            selector: fSel,
            src: clean(src, 180),
            name: clean(name, 80),
            title: clean(title, 80),
            rect: { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) },
          });
        }
        continue;
      }

      const role = (el.getAttribute('role') || '').toLowerCase();
      const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';

      if (hasExplicitInteractiveSignal(el, tag, role, win)) {
        const isInputKind = ['input', 'textarea', 'select'].includes(tag) || ['textbox', 'searchbox', 'combobox', 'spinbutton'].includes(role);
        const isLinkKind = tag === 'a' || role === 'link';
        const skipKind = (!opts.includeInputs && isInputKind) || (!opts.includeLinks && isLinkKind);
        if (!skipKind) {
          const visible = isVisibleEl(el, win);
          const rect = el.getBoundingClientRect();
          const inVp = visible ? inViewportRect(rect, win) : false;
          if ((!opts.onlyVisible || visible) && (!opts.onlyInViewport || inVp)) {
            const selectorRoot = (el === container && doc) ? doc : container;
            const label = resolveLabel(el, doc);
            const rawText = (tag === 'input' || tag === 'textarea' || tag === 'select') ? '' : clean(el.innerText || el.textContent || '', 120);
            const selector = buildSelector(el, selectorRoot);
            const states = collectStates(el, tag);
            if (!visible) states.push('hidden');

            const isIconOnly = !rawText && !!(el.querySelector && el.querySelector('svg, img, i, [class*="icon"]'));
            const item = {
              tag,
              role: role || (tag === 'a' ? 'link' : tag === 'button' ? 'button' : tag),
              label,
              selector,
            };
            if (inputType) item.type = inputType;
            else if (tag === 'button' && el.getAttribute('type')) item.type = el.getAttribute('type');
            if (rawText && rawText !== label) item.text = rawText;
            if (tag === 'a' && el.getAttribute('href')) item.href = clean(el.getAttribute('href'), 160);
            if (isInputKind) {
              if (inputType === 'password') {
                item.value = el.value ? '***' : '';
              } else if (el.value !== undefined && el.value !== '') {
                item.value = clean(el.value, 100);
              }
            }
            if (states.length) item.states = states;
            item.rect = { x: Math.round(rect.left), y: Math.round(rect.top), w: Math.round(rect.width), h: Math.round(rect.height) };
            item.in_viewport = inVp;
            if (isIconOnly) item.is_icon_only = true;
            if (shadowHosts.length) {
              item.in_shadow = true;
              item.shadow_hosts = shadowHosts.slice();
            }
            if (frameLabel !== 'main') {
              item.frame = frameLabel;
              if (frameSelector) item.frame_selector = frameSelector;
            }
            if (opts.includeHtmlSnippet) {
              item.html = clean(el.outerHTML || '', 300);
            }
            const searchHaystack = [
              label, rawText, tag, item.role, selector, item.href || '',
              el.id || '', el.getAttribute('name') || '', el.getAttribute('data-testid') || '',
              el.getAttribute('title') || '', el.getAttribute('aria-label') || '',
              typeof el.className === 'string' ? el.className : '',
            ].join(' ').toLowerCase();
            results.push({ item, searchHaystack });
          }
        }
      }

      if (el.shadowRoot) {
        shadowRootsScanned += 1;
        const hostSel = buildSelector(el, (el === container && doc) ? doc : container);
        walkRoot(el.shadowRoot, doc, win, frameLabel, frameSelector, shadowHosts.concat([hostSel]), false);
      }
    }
  };

  walkRoot(rootEl, document, window, 'main', '', [], rootEl !== document);

  const totalBeforeFilter = results.length;
  const q = opts.query.toLowerCase();
  const filtered = q
    ? results.filter((entry) => entry.searchHaystack.includes(q))
    : results;

  const totalFound = filtered.length;
  const slice = filtered.slice(opts.offset, opts.offset + opts.limit);
  const items = [];
  let charBudget = 0;
  for (const entry of slice) {
    const encoded = JSON.stringify(entry.item);
    if (items.length > 0 && charBudget + encoded.length > opts.maxResponseChars) {
      break;
    }
    items.push(entry.item);
    charBudget += encoded.length + 1;
  }
  const returned = items.length;
  const hasMore = opts.offset + returned < totalFound;
  const payload = {
    status: 'success',
    url: location.href,
    title: document.title,
    total_before_filter: totalBeforeFilter,
    total_found: totalFound,
    offset: opts.offset,
    limit: opts.limit,
    returned,
    has_more: hasMore,
    next_offset: hasMore ? opts.offset + returned : null,
    shadow_roots_scanned: shadowRootsScanned,
    same_origin_iframes_scanned: sameOriginIframesScanned,
    cross_origin_iframes: crossOriginIframes,
    elements: items.map((it, i) => Object.assign({ index: opts.offset + i + 1 }, it)),
  };
  if (opts.includeHtmlSnippet && opts.rootSelector && rootEl !== document) {
    payload.root_html = String(rootEl.outerHTML || '').slice(0, opts.maxRootHtmlChars);
  }
  return payload;
}"""


def _build_inspect_dom_opts(
    *,
    query: str = "",
    root_selector: str = "",
    only_visible: bool = True,
    only_in_viewport: bool = False,
    include_inputs: bool = True,
    include_links: bool = True,
    include_pointer_elements: bool = True,
    include_html_snippet: bool = False,
    offset: int = 0,
    limit: int = 40,
    max_response_chars: int = _MAX_INSPECT_RESPONSE_CHARS,
    max_root_html_chars: int = _MAX_ROOT_HTML_CHARS,
) -> dict[str, Any]:
    return {
        "query": (query or "").strip(),
        "rootSelector": (root_selector or "").strip(),
        "onlyVisible": bool(only_visible),
        "onlyInViewport": bool(only_in_viewport),
        "includeInputs": bool(include_inputs),
        "includeLinks": bool(include_links),
        "includePointerElements": bool(include_pointer_elements),
        "includeHtmlSnippet": bool(include_html_snippet),
        "offset": max(0, int(offset or 0)),
        "limit": max(1, min(int(limit or 40), 200)),
        "maxResponseChars": max(2000, int(max_response_chars)),
        "maxRootHtmlChars": max(500, int(max_root_html_chars)),
    }


def _build_inspect_dom_js(**kwargs: Any) -> str:
    """Build a self-contained browser JS expression for CDP Runtime.evaluate."""
    opts = _build_inspect_dom_opts(**kwargs)
    return f"({_INSPECT_DOM_FN_JS})({json.dumps(opts, ensure_ascii=False)})"


_SUPPORTED_ACTIONS = frozenset(
    {
        "click",
        "dblclick",
        "hover",
        "fill",
        "select",
        "press",
        "paste",
        "scroll",
        "eval",
        "back",
        "forward",
        "reload",
    }
)


def _build_action_js(
    action: str,
    *,
    target: str = "",
    value: str = "",
    wait_selector: str = "",
    wait_url: str = "",
) -> str:
    act = (action or "").strip().lower()
    if act not in _SUPPORTED_ACTIONS:
        raise ValueError(
            f"Aksi '{action}' tidak didukung. Pilih: {', '.join(sorted(_SUPPORTED_ACTIONS))}"
        )
    tgt = (target or "").strip()
    val = value or ""

    if act in ("click", "dblclick", "hover", "fill", "select") and not tgt:
        raise ValueError(
            f"Aksi '{act}' membutuhkan 'target' (@ref, text=..., css=..., atau loc=role:...)."
        )
    if act == "press" and not val.strip():
        raise ValueError("Aksi 'press' membutuhkan 'value' nama tombol (mis. Enter, Tab, Escape).")
    if act == "eval" and not val.strip():
        raise ValueError("Aksi 'eval' membutuhkan 'value' ekspresi/fungsi JS.")

    snippet = {
        "click": f"receipt = await page.click({json.dumps(tgt)});",
        "dblclick": f"receipt = await page.dblclick({json.dumps(tgt)});",
        "hover": f"receipt = await page.hover({json.dumps(tgt)});",
        "fill": f"receipt = await page.fill({json.dumps(tgt)}, {json.dumps(val)});",
        "select": f"receipt = await page.selectOption({json.dumps(tgt)}, {json.dumps(val)});",
        "press": (
            f"if ({json.dumps(tgt)}) {{ await page.focus({json.dumps(tgt)}); }}\n"
            f"await page.keyboard.press({json.dumps(val.strip())});"
        ),
        "paste": (
            f"if ({json.dumps(tgt)}) {{ await page.click({json.dumps(tgt)}); }}\n"
            f"await page.keyboard.paste({json.dumps(val)});"
        ),
        "scroll": (
            "{\n"
            f"  const parts = String({json.dumps(val or '0,500')}).split(',').map((n) => Number(n.trim()) || 0);\n"
            "  const dx = parts.length > 1 ? parts[0] : 0;\n"
            "  const dy = parts.length > 1 ? parts[1] : (parts[0] || 500);\n"
            "  await page.mouse.wheel(dx, dy, { label: 'scroll page' });\n"
            "}"
        ),
        "eval": f"evalResult = await page.evaluate((code) => eval(code), {json.dumps(val)});",
        "back": "await page.evaluate(() => history.back()); await page.waitForLoadState();",
        "forward": "await page.evaluate(() => history.forward()); await page.waitForLoadState();",
        "reload": "await page.reload();",
    }[act]

    waits = ""
    if wait_selector.strip():
        waits += f"\nawait page.waitForSelector({json.dumps(wait_selector.strip())}, {{ timeout: 10000 }});"
    if wait_url.strip():
        waits += f"\nawait page.waitForURL({json.dumps(wait_url.strip())}, {{ timeout: 10000 }});"
    return snippet + waits

_ENSURE_SPACE_JS = r"""
function _resolveSpaceEntry(spaces, spaceTarget) {
  const raw = String(spaceTarget ?? "").trim();
  if (!raw) return null;
  let found = spaces.find((s) => s.name && s.name === raw);
  if (found) return found;
  found = spaces.find((s) => String(s.id) === raw);
  if (found) return found;
  const idxMatch = raw.match(/^(?:#|index:|space\s+)(\d+)$/i);
  if (idxMatch) {
    const idx = Number(idxMatch[1]) - 1;
    if (idx >= 0 && idx < spaces.length) return spaces[idx];
  }
  return null;
}
function _spaceRef(entry) {
  return entry.name ? entry.name : entry.id;
}
async function _activateEntry(entry) {
  const ref = _spaceRef(entry);
  if (entry.ownership === "user") {
    return await claimTaskSpace(ref);
  }
  if (entry.ownership === "agentDelegatedToUser") {
    return await takeOverTaskSpace(ref);
  }
  return await useTaskSpace(ref);
}
async function _ensureSpace(spaceName) {
  const spaces = await listTaskSpaces();
  const entry = _resolveSpaceEntry(spaces, spaceName);
  if (!entry) {
    return await createTaskSpace(spaceName);
  }
  return await _activateEntry(entry);
}
async function _pickPage(task, label) {
  const pages = await task.pages();
  const target = pages.find((p) => p.label === label);
  if (target) return target;
  if (pages.length > 0 && (!label || label === "p1")) return pages[0];
  return task.page(label || "p1");
}
async function _focusTarget(task, page) {
  try {
    if (page && page.targetId && typeof task.cdp === "function") {
      await task.cdp("Target.activateTarget", { targetId: page.targetId });
    }
  } catch (_) {}
  try {
    if (page && typeof page.cdp === "function") {
      await page.cdp("Page.bringToFront");
    }
  } catch (_) {}
}
function _normHostPort(urlStr) {
  try {
    const u = new URL(urlStr);
    const h = (u.hostname || "").toLowerCase().replace(/^www\./, "");
    if (!h) return "";
    if (h === "localhost" || h === "127.0.0.1") return h + ":" + (u.port || "");
    return h;
  } catch (_) {
    return "";
  }
}
function _urlMatchScore(tabUrl, targetUrl) {
  try {
    if (!tabUrl || !/^https?:\/\//i.test(tabUrl)) return 0;
    const t = new URL(targetUrl);
    const c = new URL(tabUrl);
    const th = _normHostPort(targetUrl);
    const ch = _normHostPort(tabUrl);
    if (!th || !ch || th !== ch) return 0;
    const tFull = (t.origin + t.pathname).replace(/\/+$/, "");
    const cFull = (c.origin + c.pathname).replace(/\/+$/, "");
    if (cFull === tFull && (c.search === t.search || !t.search)) return 3;
    const tPath = (t.pathname || "/").replace(/\/+$/, "") || "/";
    const cPath = (c.pathname || "/").replace(/\/+$/, "") || "/";
    if (tPath !== "/" && cPath.startsWith(tPath)) return 2;
    return 1;
  } catch (_) {
    return 0;
  }
}
function _titleHintMatches(titles, hintWords) {
  if (!Array.isArray(titles) || !hintWords.length) return false;
  const hay = titles.join(" ").toLowerCase();
  return hintWords.some((w) => w && hay.includes(w));
}
"""


def _find_ego_binary() -> str:
    from src.utils.platform_support import (
        EGO_INSTALL_ADVICE,
        find_ego_binary,
        get_ego_unsupported_reason,
        is_ego_lite_supported,
    )

    if not is_ego_lite_supported():
        raise RuntimeError(
            get_ego_unsupported_reason()
            or "XiaoDesk hanya mendukung Ego Lite di Windows dan macOS."
        )
    exe = find_ego_binary()
    if exe:
        return exe
    raise FileNotFoundError(EGO_INSTALL_ADVICE)


def _run_subprocess_sync(cmd: list[str], *, timeout: int = 45) -> tuple[int, str, str]:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        **_SUBPROCESS_KW,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _parse_ego_output(combined: str) -> tuple[Any | None, str, str]:
    """Extract structured JSON marker and trailing TaskSpace status line from ego-browser output."""
    lines = [line for line in combined.splitlines()]
    payload: Any | None = None
    space_status = ""
    kept_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith(_MARKER):
            raw_json = stripped[len(_MARKER) :].strip()
            try:
                payload = json.loads(raw_json)
            except json.JSONDecodeError:
                pass
            continue
        kept_lines.append(line)

    for line in reversed(kept_lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]") and (":" in s or "closed" in s):
            space_status = s
            break

    return payload, space_status, "\n".join(kept_lines).strip()


def _bring_ego_window_to_front() -> bool:
    """Best-effort OS window activation so the Ego Lite space is visible on screen."""
    try:
        if sys.platform == "win32":
            from src.mcp.tools.desktop.service import focus_process_window_win32

            win = focus_process_window_win32(["ego.exe", "ego lite"], timeout_seconds=1.5)
            return bool(win and win.get("is_foreground"))
        if sys.platform == "darwin":
            from src.utils.platform_support import find_ego_gui_binary

            ego_gui = find_ego_gui_binary()
            if ego_gui:
                res = subprocess.run(
                    ["open", "-a", ego_gui],
                    capture_output=True,
                    timeout=5,
                )
                return res.returncode == 0
    except Exception as exc:
        logger.debug("Bring Ego window to front skipped: %s", exc)
    return False


def _build_reuse_hint_words(target_url: str, original_query: str = "", matched_title: str = "") -> list[str]:
    words: list[str] = []
    parsed = urlparse(target_url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if host and host not in ("localhost", "127.0.0.1"):
        stem = host.split(".")[0]
        if len(stem) >= 3:
            words.append(stem)
        words.append(host)
    for raw in (original_query, matched_title):
        for tok in re.findall(r"[a-z0-9]+", (raw or "").lower()):
            if len(tok) >= 3 and tok not in words:
                words.append(tok)
    return words[:8]


class EgoBrowserService:
    """Manage TaskSpaces, Page navigation/actions, snapshots, screenshots, and JS scripts in Ego Lite."""

    def __init__(
        self,
        *,
        binary_path: str | None = None,
        memory_service=None,
        output_dir: Path | None = None,
    ) -> None:
        self._binary_override = binary_path
        self._cached_guide: str | None = None
        self._memory_service = memory_service
        self._output_dir = Path(output_dir) if output_dir is not None else None

    def _resolve_output_dir(self) -> Path:
        if self._output_dir is not None:
            return self._output_dir
        from src.utils.user_hub import resolve_output_dir

        return resolve_output_dir()

    def _get_memory(self):
        if self._memory_service is None:
            from src.mcp.tools.skills.service import SkillMemoryService

            self._memory_service = SkillMemoryService()
        return self._memory_service

    @staticmethod
    def _looks_like_explicit_url(raw: str) -> bool:
        text = (raw or "").strip()
        if not text or " " in text:
            return False
        if text.startswith(("http://", "https://", "file://", "about:")):
            return True
        if text.lower().startswith("localhost"):
            return True
        host_part = text.split("/", 1)[0].split(":", 1)[0]
        return "." in host_part and len(host_part.rsplit(".", 1)[-1]) >= 2

    def _binary(self) -> str:
        return self._binary_override or _find_ego_binary()

    async def _run_mjs(self, script_body: str, *, timeout: int = 45) -> dict[str, Any]:
        exe = self._binary()
        script_dir = Path(tempfile.gettempdir()) / "xiaovox_ego_scripts"
        script_dir.mkdir(parents=True, exist_ok=True)
        script_file = script_dir / f"ego_{uuid.uuid4().hex[:12]}.mjs"
        script_file.write_text(script_body, encoding="utf-8")
        file_uri = script_file.resolve().as_uri()

        def _exec() -> tuple[int, str, str]:
            try:
                return _run_subprocess_sync(
                    [exe, "nodejs", "-e", f"await import('{file_uri}')"],
                    timeout=timeout,
                )
            finally:
                try:
                    script_file.unlink(missing_ok=True)
                except OSError:
                    pass

        rc, stdout, stderr = await asyncio.to_thread(_exec)
        # Note: on Windows ego-browser nodejs prints console output on stderr.
        combined = "\n".join(part for part in (stdout.strip(), stderr.strip()) if part)
        payload, space_status, raw_log = _parse_ego_output(combined)

        if rc != 0:
            return {
                "status": "error",
                "exit_code": rc,
                "space_status": space_status,
                "message": (raw_log or f"ego-browser exited with code {rc}")[-1500:],
            }
        if isinstance(payload, dict):
            if space_status and "space_status" not in payload:
                payload["space_status"] = space_status
            return payload
        return {
            "status": "success",
            "output": raw_log[:_MAX_OUTPUT_CHARS],
            "space_status": space_status,
        }

    async def guide(self, section: str = "") -> dict[str, Any]:
        if self._cached_guide is None:
            exe = self._binary()
            rc, stdout, stderr = await asyncio.to_thread(
                _run_subprocess_sync, [exe, "skill"], timeout=15
            )
            text = (stdout or stderr).strip()
            if rc != 0 and not text:
                return {"status": "error", "message": "Gagal mengambil panduan ego-browser skill."}
            self._cached_guide = text

        guide_text = self._cached_guide
        needle = (section or "").strip().lower()
        if needle:
            chunks = guide_text.split("\n## ")
            matched = [c if i == 0 else "## " + c for i, c in enumerate(chunks) if needle in c.lower()]
            if matched:
                guide_text = "\n\n".join(matched)
        return {
            "status": "success",
            "section": section or "full",
            "guide": guide_text[:_MAX_OUTPUT_CHARS],
        }

    async def list_spaces(self) -> dict[str, Any]:
        script = (
            "const rawSpaces = await listTaskSpaces();\n"
            "const spaces = rawSpaces.map((s, idx) => Object.assign({}, s, {\n"
            "  index: idx + 1,\n"
            "  display_label: `#${idx + 1} (id=${s.id}): ${s.name || '(tanpa nama)'}`,\n"
            "}));\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify({{ status: 'success', count: spaces.length, spaces, hint: 'Gunakan ego.focus_space(space=id/name/#index) untuk menampilkan space di layar, atau ego.close_space(space=id/name/#index) untuk menutup space.' }}));\n"
        )
        res = await self._run_mjs(script, timeout=20)
        exe = self._binary()
        rc, out, err = await asyncio.to_thread(
            _run_subprocess_sync, [exe, "import", "list"], timeout=10
        )
        if rc == 0:
            res["importable_profiles"] = (out or err).strip()[:2000]
        return res

    async def focus_space(
        self,
        space: str,
        *,
        page_label: str = "",
        snapshot: bool = True,
        bring_to_front: bool = True,
    ) -> dict[str, Any]:
        sp = (space or "").strip()
        if not sp:
            raise ValueError("Parameter 'space' (id, nama, atau #nomor) wajib diisi.")
        lbl = (page_label or "").strip()
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            "const spaces = await listTaskSpaces();\n"
            f"const entry = _resolveSpaceEntry(spaces, {json.dumps(sp)});\n"
            "if (!entry) {\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify({{ status: 'error', message: 'Space tidak ditemukan. Panggil ego.spaces untuk melihat daftar id/nama/#nomor.' }}));\n"
            "} else {\n"
            "  const wasUser = entry.ownership === 'user';\n"
            "  const task = await _activateEntry(entry);\n"
            "  const tabs = await task.tabs();\n"
            "  const pages = await task.pages();\n"
            f"  const reqLabel = {json.dumps(lbl)};\n"
            "  let page = reqLabel ? pages.find((p) => p.label === reqLabel) : null;\n"
            "  if (!page) {\n"
            "    const activeTab = tabs.find((t) => t.active && t.label);\n"
            "    if (activeTab) page = pages.find((p) => p.label === activeTab.label);\n"
            "  }\n"
            "  if (!page && pages.length > 0) page = pages[0];\n"
            "  if (page) await _focusTarget(task, page);\n"
            f"  const snap = (page && {json.dumps(bool(snapshot))}) ? await page.snapshot({{ scope: 'only_within_viewport' }}) : '';\n"
            "  const out = {\n"
            "    status: 'success',\n"
            "    space_id: entry.id,\n"
            "    space: entry.name || String(entry.id),\n"
            "    ownership: entry.ownership,\n"
            "    page_label: page ? page.label : '',\n"
            "    url: page ? await page.url() : '',\n"
            "    title: page ? await page.title() : '',\n"
            "    tab_count: tabs.length,\n"
            "    tabs: tabs.map((t) => ({ label: t.label || '', title: t.title || '', url: t.url || '', active: !!t.active, openedBy: t.openedBy || '' })),\n"
            "    snapshot: snap,\n"
            "  };\n"
            "  if (wasUser) {\n"
            "    try { await task.handOff(); } catch (_) {}\n"
            "  }\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify(out));\n"
            "}\n"
        )
        res = await self._run_mjs(script, timeout=30)
        if res.get("status") == "success":
            if bring_to_front:
                res["window_focused"] = await asyncio.to_thread(_bring_ego_window_to_front)
            _apply_snapshot_paging(res, max_chars=_COMPACT_SNAPSHOT_CHARS)
        return res

    async def close_space(
        self,
        space: str,
        *,
        confirm_close_user_tabs: bool = False,
    ) -> dict[str, Any]:
        sp = (space or "").strip()
        if not sp:
            raise ValueError("Parameter 'space' (id, nama, atau #nomor) wajib diisi.")
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            "const spaces = await listTaskSpaces();\n"
            f"const entry = _resolveSpaceEntry(spaces, {json.dumps(sp)});\n"
            "if (!entry) {\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify({{ status: 'info', message: 'Space tidak ditemukan atau sudah tertutup.' }}));\n"
            f"}} else if (!{json.dumps(bool(confirm_close_user_tabs))} && (entry.ownership === 'user' || entry.createdBy === 'user')) {{\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify({{\n"
            "    status: 'confirmation_required',\n"
            "    space_id: entry.id,\n"
            "    space: entry.name || String(entry.id),\n"
            "    created_by: entry.createdBy || '',\n"
            "    recent_tab_titles: entry.recentTabTitles || [],\n"
            "    message: 'Space ini milik pengguna atau berisi tab pengguna. Demi keamanan (human-in-the-loop), minta konfirmasi pengguna dulu lalu panggil ego.close_space ulang dengan confirm_close_user_tabs=true jika pengguna setuju.',\n"
            "  }));\n"
            "} else {\n"
            "  const task = await _activateEntry(entry);\n"
            "  const tabs = await task.tabs();\n"
            "  const hasUserTab = tabs.some((t) => t.openedBy === 'unknown');\n"
            f"  if (hasUserTab && !{json.dumps(bool(confirm_close_user_tabs))}) {{\n"
            f"    console.log({json.dumps(_MARKER)} + JSON.stringify({{\n"
            "      status: 'confirmation_required',\n"
            "      space_id: entry.id,\n"
            "      space: entry.name || String(entry.id),\n"
            "      tabs: tabs.map((t) => ({ label: t.label || '', title: t.title || '', url: t.url || '', openedBy: t.openedBy || '' })),\n"
            "      message: 'Space ini berisi tab yang dibuka pengguna. Minta konfirmasi pengguna terlebih dahulu lalu panggil lagi dengan confirm_close_user_tabs=true.',\n"
            "    }));\n"
            "  } else {\n"
            "    let closedCount = 0;\n"
            "    if (!hasUserTab) {\n"
            "      closedCount = tabs.length;\n"
            "      await task.finish({ keep: [] });\n"
            "    } else {\n"
            "      const pages = await task.pages();\n"
            "      for (const p of [...pages].reverse()) {\n"
            "        try { await p.close(); closedCount += 1; } catch (_) {}\n"
            "      }\n"
            "      try { await task.finish({ keep: [] }); } catch (_) {}\n"
            "    }\n"
            "    const remaining = await listTaskSpaces();\n"
            f"    console.log({json.dumps(_MARKER)} + JSON.stringify({{\n"
            "      status: 'success',\n"
            "      closed_space_id: entry.id,\n"
            "      closed_space: entry.name || String(entry.id),\n"
            "      closed_tabs: closedCount,\n"
            "      remaining_spaces_count: remaining.length,\n"
            "    }));\n"
            "  }\n"
            "}\n"
        )
        return await self._run_mjs(script, timeout=30)

    async def screenshot(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        filename: str = "",
        full_page: bool = False,
    ) -> dict[str, Any]:
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        raw_name = Path(str(filename or "").strip()).name
        if not raw_name:
            ts = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S")
            raw_name = f"ego_{ts}.png"
        safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", raw_name).strip("._") or "ego_shot.png"
        if not safe_name.lower().endswith(".png"):
            safe_name = Path(safe_name).stem + ".png"

        shot_dir = self._resolve_output_dir() / "Screenshots"
        shot_dir.mkdir(parents=True, exist_ok=True)
        out_path = (shot_dir / safe_name).resolve()
        out_path.relative_to(shot_dir.resolve())
        posix_path = str(out_path).replace("\\", "/")

        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            f"const saved = await page.screenshot({{ path: {json.dumps(posix_path)}, fullPage: {json.dumps(bool(full_page))} }});\n"
            "const result = {\n"
            "  status: 'success',\n"
            "  space: task.name || String(task.spaceId),\n"
            "  page_label: page.label,\n"
            "  url: await page.url(),\n"
            "  title: await page.title(),\n"
            "  path: saved || " + json.dumps(posix_path) + ",\n"
            "  full_page: " + json.dumps(bool(full_page)) + ",\n"
            "};\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        res = await self._run_mjs(script, timeout=30)
        if res.get("status") == "success" and out_path.is_file():
            res["path"] = str(out_path)
            res["size_bytes"] = out_path.stat().st_size
        return res

    async def import_profile(self, browser: str = "chrome", profile: str = "Default") -> dict[str, Any]:
        b = (browser or "").strip().lower()
        if b not in ("chrome", "edge", "brave"):
            raise ValueError("Browser harus salah satu dari: chrome, edge, brave.")
        prof = (profile or "Default").strip() or "Default"
        exe = self._binary()
        rc, out, err = await asyncio.to_thread(
            _run_subprocess_sync,
            [exe, "import", "--browser", b, "--profile", prof],
            timeout=60,
        )
        msg = (out or err).strip()
        return {
            "status": "success" if rc == 0 else "error",
            "browser": b,
            "profile": prof,
            "message": msg[:2000],
        }

    async def find_website(self, query: str, *, limit: int = 5) -> dict[str, Any]:
        mem = self._get_memory()
        return await asyncio.to_thread(mem.resolve_website_sync, query, limit=limit)

    async def open_url(
        self,
        url: str,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        new_tab: bool = False,
        reuse_existing: bool = True,
        bring_to_front: bool = True,
        snapshot_scope: str = "only_within_viewport",
    ) -> dict[str, Any]:
        raw_url = (url or "").strip()
        if not raw_url:
            raise ValueError("URL atau nama website tidak boleh kosong.")

        resolved_match: dict[str, Any] | None = None
        alternatives: list[dict[str, Any]] = []
        original_query = ""
        if not self._looks_like_explicit_url(raw_url):
            original_query = raw_url
            mem = self._get_memory()
            lookup = await asyncio.to_thread(mem.resolve_website_sync, raw_url, limit=5)
            best = lookup.get("best")
            if best is None or float(best.get("score") or 0) < 0.60:
                return {
                    "status": "not_found",
                    "query": raw_url,
                    "matches": lookup.get("matches", []),
                    "message": (
                        f"Website '{raw_url}' tidak ditemukan di skill maupun riwayat Ego Lite. "
                        "Sebutkan URL lengkap atau simpan dulu dengan skills.save."
                    ),
                }
            resolved_match = best
            alternatives = (lookup.get("matches") or [])[1:4]
            raw_url = best["url"]
        elif not raw_url.startswith(("http://", "https://", "file://", "about:")):
            raw_url = "https://" + raw_url
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        raw_scope = (snapshot_scope or "only_within_viewport").strip().lower()
        scope = "full_page" if raw_scope == "full_page" else "only_within_viewport"
        hint_words = _build_reuse_hint_words(
            raw_url,
            original_query=original_query,
            matched_title=str((resolved_match or {}).get("title") or ""),
        )
        can_reuse = bool(reuse_existing and not new_tab and raw_url.startswith(("http://", "https://")))

        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const targetUrl = {json.dumps(raw_url)};\n"
            f"const spName = {json.dumps(sp)};\n"
            f"const reqLabel = {json.dumps(lbl)};\n"
            f"const wantReuse = {json.dumps(can_reuse)};\n"
            f"const hintWords = {json.dumps(hint_words)};\n"
            f"const snapScope = {json.dumps(scope)};\n"
            "const spaces = await listTaskSpaces();\n"
            "let reusedTask = null;\n"
            "let reusedPage = null;\n"
            "let reusedEntry = null;\n"
            "if (wantReuse) {\n"
            "  const primary = _resolveSpaceEntry(spaces, spName);\n"
            "  const candidates = [];\n"
            "  if (primary) candidates.push({ entry: primary, mustCheck: true });\n"
            "  for (const s of spaces) {\n"
            "    if (primary && s.id === primary.id) continue;\n"
            "    if (s.ownership !== 'user') {\n"
            "      candidates.push({ entry: s, mustCheck: true });\n"
            "    } else if (_titleHintMatches(s.recentTabTitles, hintWords)) {\n"
            "      candidates.push({ entry: s, mustCheck: false });\n"
            "    }\n"
            "  }\n"
            "  let bestScore = 0;\n"
            "  for (const cand of candidates) {\n"
            "    const e = cand.entry;\n"
            "    const wasUser = e.ownership === 'user';\n"
            "    let t;\n"
            "    try { t = await _activateEntry(e); } catch (_) { continue; }\n"
            "    let tabs = [];\n"
            "    try { tabs = await t.tabs(); } catch (_) {}\n"
            "    let localBest = null;\n"
            "    let localScore = 0;\n"
            "    for (const tab of tabs) {\n"
            "      const sc = _urlMatchScore(tab.url, targetUrl);\n"
            "      if (sc > localScore && tab.page) {\n"
            "        localScore = sc;\n"
            "        localBest = tab.page;\n"
            "      }\n"
            "    }\n"
            "    if (localScore > bestScore && localBest) {\n"
            "      if (reusedTask && reusedEntry && reusedEntry.id !== e.id && reusedEntry.ownership === 'user') {\n"
            "        try { await reusedTask.handOff(); } catch (_) {}\n"
            "      }\n"
            "      bestScore = localScore;\n"
            "      reusedTask = t;\n"
            "      reusedPage = localBest;\n"
            "      reusedEntry = e;\n"
            "      if (bestScore >= 3) break;\n"
            "    } else if (wasUser) {\n"
            "      try { await t.handOff(); } catch (_) {}\n"
            "    }\n"
            "  }\n"
            "}\n"
            "let task;\n"
            "let page;\n"
            "let reusedExisting = false;\n"
            "let spaceId = null;\n"
            "let spaceOut = spName;\n"
            "if (reusedTask && reusedPage) {\n"
            "  task = reusedTask;\n"
            "  page = reusedPage;\n"
            "  reusedExisting = true;\n"
            "  spaceId = reusedEntry.id;\n"
            "  spaceOut = reusedEntry.name || String(reusedEntry.id);\n"
            "} else {\n"
            "  const existingTarget = _resolveSpaceEntry(spaces, spName);\n"
            "  task = existingTarget ? await _activateEntry(existingTarget) : await createTaskSpace(spName);\n"
            f"  page = { 'await task.newPage()' if new_tab else 'await _pickPage(task, reqLabel)' };\n"
            "  await page.goto(targetUrl);\n"
            "  spaceId = task.spaceId;\n"
            "  spaceOut = task.name || String(task.spaceId);\n"
            "}\n"
            f"if ({json.dumps(bool(bring_to_front))}) {{ await _focusTarget(task, page); }}\n"
            "const snap = await page.snapshot({ scope: snapScope });\n"
            "const result = {\n"
            "  status: 'success',\n"
            "  reused_existing: reusedExisting,\n"
            "  space_id: spaceId,\n"
            "  space: spaceOut,\n"
            "  page_label: page.label,\n"
            "  url: await page.url(),\n"
            "  title: await page.title(),\n"
            "  snapshot: snap,\n"
            "};\n"
            "if (reusedExisting) {\n"
            "  result.note = 'Tab sudah terbuka — langsung difokuskan tanpa memuat ulang. Gunakan new_tab=true atau reuse_existing=false jika memang ingin membuka ulang.';\n"
            "}\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        res = await self._run_mjs(script, timeout=45)
        if res.get("status") == "success" and bring_to_front:
            res["window_focused"] = await asyncio.to_thread(_bring_ego_window_to_front)
        max_len = _FULL_SNAPSHOT_CHARS if scope == "full_page" else _COMPACT_SNAPSHOT_CHARS
        _apply_snapshot_paging(res, max_chars=max_len)
        if resolved_match is not None:
            res["resolved_from"] = resolved_match.get("source")
            res["matched_title"] = resolved_match.get("title")
            res["confidence"] = resolved_match.get("score")
            if alternatives:
                res["alternatives"] = alternatives
        if res.get("status") == "success" and str(res.get("url") or "").startswith(("http://", "https://")):
            try:
                await asyncio.to_thread(
                    self._get_memory().record_success_sync,
                    kind="website",
                    target=str(res["url"]),
                    title=str(res.get("title") or ""),
                    aliases=original_query,
                )
            except Exception as exc:
                logger.debug("Record website success skipped: %s", exc)
        return res

    async def snapshot(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        scope: str = "only_within_viewport",
        root: str = "",
        offset: int = 0,
        max_chars: int = 0,
    ) -> dict[str, Any]:
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        raw_scope = (scope or "only_within_viewport").strip().lower()
        if raw_scope == "viewport":
            raw_scope = "only_within_viewport"
        sc = raw_scope if raw_scope in ("only_within_viewport", "full_page", "subtree") else "only_within_viewport"
        opts: dict[str, Any] = {"scope": sc}
        if sc == "subtree" and root.strip():
            opts["root"] = root.strip()
        default_limit = _FULL_SNAPSHOT_CHARS if sc in ("full_page", "subtree") else _COMPACT_SNAPSHOT_CHARS
        effective_max = int(max_chars) if max_chars and int(max_chars) > 0 else default_limit
        safe_offset = max(0, int(offset or 0))

        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            f"const snap = await page.snapshot({json.dumps(opts)});\n"
            "const result = {\n"
            "  status: 'success',\n"
            "  space: task.name,\n"
            "  page_label: page.label,\n"
            "  url: await page.url(),\n"
            "  title: await page.title(),\n"
            "  snapshot: snap,\n"
            "};\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        res = await self._run_mjs(script, timeout=30)
        return _apply_snapshot_paging(res, max_chars=effective_max, offset=safe_offset)

    async def inspect_dom(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        query: str = "",
        root_selector: str = "",
        only_visible: bool = True,
        only_in_viewport: bool = False,
        include_inputs: bool = True,
        include_links: bool = True,
        include_pointer_elements: bool = True,
        include_html_snippet: bool = False,
        offset: int = 0,
        limit: int = 40,
    ) -> dict[str, Any]:
        """Inspect DOM via JavaScript to expose all interactive controls (including icon buttons, onclick divs, Shadow DOM, same-origin iframes)."""
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        inspect_opts = _build_inspect_dom_opts(
            query=query,
            root_selector=root_selector,
            only_visible=only_visible,
            only_in_viewport=only_in_viewport,
            include_inputs=include_inputs,
            include_links=include_links,
            include_pointer_elements=include_pointer_elements,
            include_html_snippet=include_html_snippet,
            offset=offset,
            limit=limit,
        )
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            f"const payload = await page.evaluate({_INSPECT_DOM_FN_JS}, {json.dumps(inspect_opts, ensure_ascii=False)});\n"
            "const result = Object.assign({ space: task.name, page_label: page.label }, payload);\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        return await self._run_mjs(script, timeout=30)

    async def act(
        self,
        action: str,
        *,
        target: str = "",
        value: str = "",
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        wait_selector: str = "",
        wait_url: str = "",
        snapshot_after: bool = True,
    ) -> dict[str, Any]:
        act = (action or "").strip().lower()
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        action_js = _build_action_js(
            act,
            target=target,
            value=value,
            wait_selector=wait_selector,
            wait_url=wait_url,
        )
        snap_line = "const snap = await page.snapshot();" if snapshot_after else "const snap = '';"

        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            "let receipt = null;\n"
            "let evalResult = undefined;\n"
            "try {\n"
            f"  {action_js}\n"
            f"  {snap_line}\n"
            "  const result = {\n"
            "    status: 'success',\n"
            "    space: task.name,\n"
            "    page_label: page.label,\n"
            f"    action: {json.dumps(act)},\n"
            "    url: await page.url(),\n"
            "    title: await page.title(),\n"
            "    popups: receipt && receipt.popups ? receipt.popups : [],\n"
            "    eval_result: evalResult === undefined ? null : evalResult,\n"
            "    snapshot: snap,\n"
            "  };\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
            "} catch (err) {\n"
            "  let errSnap = '';\n"
            "  try { errSnap = await page.snapshot(); } catch (_) {}\n"
            "  const errResult = {\n"
            "    status: 'error',\n"
            "    space: task.name,\n"
            "    page_label: page.label,\n"
            f"    action: {json.dumps(act)},\n"
            "    message: String(err && err.message ? err.message : err),\n"
            "    url: await page.url().catch(() => ''),\n"
            "    title: await page.title().catch(() => ''),\n"
            "    snapshot: errSnap,\n"
            "    hint: 'Gunakan @ref terbaru di snapshot ini, selector text=.../css=.../loc=role:..., atau panggil ego.inspect_dom untuk menemukan selector CSS tombol kecil/ikon/tersembunyi.',\n"
            "  };\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify(errResult));\n"
            "}\n"
        )
        res = await self._run_mjs(script, timeout=45)
        return _apply_snapshot_paging(res, max_chars=_COMPACT_SNAPSHOT_CHARS)

    async def batch(
        self,
        steps: str | list[dict[str, Any]],
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        snapshot_after: bool = True,
    ) -> dict[str, Any]:
        """Run multiple browser actions sequentially in one Ego Lite Node round."""
        if isinstance(steps, str):
            try:
                parsed_steps = json.loads(steps)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Format JSON steps tidak valid: {exc}") from exc
        else:
            parsed_steps = steps

        if not isinstance(parsed_steps, list) or not parsed_steps:
            raise ValueError("steps harus berupa array JSON berisi minimal 1 aksi.")
        if len(parsed_steps) > 15:
            raise ValueError("Maksimal 15 aksi dalam satu kali ego.batch.")

        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"

        step_blocks: list[str] = []
        for idx, item in enumerate(parsed_steps):
            if not isinstance(item, dict):
                raise ValueError(f"Langkah ke-{idx + 1} harus berupa objek JSON.")
            act_name = str(item.get("action") or "")
            code = _build_action_js(
                act_name,
                target=str(item.get("target") or ""),
                value=str(item.get("value") or ""),
                wait_selector=str(item.get("wait_selector") or ""),
                wait_url=str(item.get("wait_url") or ""),
            )
            step_blocks.append(
                f"  currentStep = {idx + 1}; currentAction = {json.dumps(act_name)};\n"
                "  receipt = null; evalResult = undefined;\n"
                f"  {code}\n"
                "  stepResults.push({ step: currentStep, action: currentAction, popups: receipt && receipt.popups ? receipt.popups : [], eval_result: evalResult === undefined ? null : evalResult });"
            )

        snap_line = "const snap = await page.snapshot();" if snapshot_after else "const snap = '';"
        joined_steps = "\n".join(step_blocks)
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            "const stepResults = [];\n"
            "let receipt = null;\n"
            "let evalResult = undefined;\n"
            "let currentStep = 0;\n"
            "let currentAction = '';\n"
            "try {\n"
            f"{joined_steps}\n"
            f"  {snap_line}\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify({{ status: 'success', space: task.name, page_label: page.label, completed_steps: stepResults.length, steps: stepResults, url: await page.url(), title: await page.title(), snapshot: snap }}));\n"
            "} catch (err) {\n"
            "  let errSnap = '';\n"
            "  try { errSnap = await page.snapshot(); } catch (_) {}\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify({{ status: 'error', failed_step: currentStep, action: currentAction, completed_steps: stepResults.length, steps: stepResults, message: String(err && err.message ? err.message : err), url: await page.url().catch(() => ''), title: await page.title().catch(() => ''), snapshot: errSnap }}));\n"
            "}\n"
        )
        res = await self._run_mjs(script, timeout=60)
        return _apply_snapshot_paging(res, max_chars=_COMPACT_SNAPSHOT_CHARS)

    async def finish_space(self, *, space: str = _DEFAULT_SPACE, keep_pages: str = "") -> dict[str, Any]:
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        keep_list = [p.strip() for p in (keep_pages or "").split(",") if p.strip()]
        script = (
            "const spaces = await listTaskSpaces();\n"
            f"const entry = spaces.find((s) => s.name === {json.dumps(sp)} || String(s.id) === {json.dumps(sp)});\n"
            "if (!entry) {\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify({{ status: 'info', message: 'TaskSpace tidak ditemukan atau sudah tertutup.' }}));\n"
            "} else {\n"
            "  const task = entry.ownership === 'user' ? await claimTaskSpace(entry.name || entry.id) : entry.ownership === 'agentDelegatedToUser' ? await takeOverTaskSpace(entry.name || entry.id) : await useTaskSpace(entry.name || entry.id);\n"
            f"  await task.finish({{ keep: {json.dumps(keep_list)} }});\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify({{ status: 'success', space: entry.name || sp, kept: {json.dumps(keep_list)} }}));\n"
            "}\n"
        )
        return await self._run_mjs(script, timeout=20)

    async def run_script(self, script: str, *, timeout_seconds: int = 45) -> dict[str, Any]:
        code = (script or "").strip()
        if not code:
            raise ValueError("Script ego-browser tidak boleh kosong.")
        timeout = max(5, min(int(timeout_seconds or 45), 300))
        return await self._run_mjs(code + "\n", timeout=timeout)
