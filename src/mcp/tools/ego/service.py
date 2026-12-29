"""Bridge between xiaovox MCP server and ego-browser (Ego Lite) Node runtime."""

from __future__ import annotations

import asyncio
import hmac
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from src.logging import get_logger

logger = get_logger()

_SUBPROCESS_KW = (
    {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
)
_MARKER = "__XIAOVOX_EGO_RESULT__:"
_DEFAULT_SPACE = "xiaovox"
_ACTIVE_SPACE_TTL_SECONDS = 900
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


_EXTRACT_FN_JS = r"""(opts) => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const lim = Math.max(1, Math.min(Number(opts.limit) || 40, 200));
  const out = { headings: [], links: [], tables: [], list_items: [], inputs: [] };
  for (const h of document.querySelectorAll('h1,h2,h3')) {
    const t = clean(h.innerText || h.textContent);
    if (t) out.headings.push(t.slice(0, 140));
    if (out.headings.length >= lim) break;
  }
  for (const a of document.querySelectorAll('a[href]')) {
    if (out.links.length >= lim) break;
    const href = a.href || '';
    if (!href || href.startsWith('javascript:')) continue;
    const t = clean(a.innerText || a.getAttribute('aria-label') || a.title || '');
    if (!t && !(a.getBoundingClientRect().width > 0)) continue;
    out.links.push({ text: t.slice(0, 120), href: href.slice(0, 300) });
  }
  for (const tb of document.querySelectorAll('table')) {
    if (out.tables.length >= 10) break;
    const rows = [];
    for (const tr of tb.querySelectorAll('tr')) {
      if (rows.length >= Math.min(lim, 80)) break;
      const cells = Array.from(tr.querySelectorAll('th,td')).map((c) => clean(c.innerText || c.textContent).slice(0, 160));
      if (cells.length && cells.some(Boolean)) rows.push(cells);
    }
    if (rows.length) out.tables.push({ rows });
  }
  for (const it of document.querySelectorAll('li,[role="listitem"],article')) {
    if (out.list_items.length >= lim) break;
    const t = clean(it.innerText || it.textContent);
    if (t && t.length >= 2) out.list_items.push(t.slice(0, 240));
  }
  for (const inp of document.querySelectorAll('input,textarea,select')) {
    if (out.inputs.length >= lim) break;
    out.inputs.push({
      tag: inp.tagName.toLowerCase(),
      type: inp.getAttribute('type') || '',
      name: inp.getAttribute('name') || '',
      id: inp.id || '',
      placeholder: inp.getAttribute('placeholder') || '',
      aria: inp.getAttribute('aria-label') || '',
      value: clean(inp.value || '').slice(0, 80),
    });
  }
  return out;
}"""

_CLICK_FN_JS = r"""(opts) => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const norm = (s) => clean(s).toLowerCase();
  const wantText = norm(opts.text || '');
  const wantRole = norm(opts.role || '');
  const exact = !!opts.exact;
  const target = String(opts.target || '').trim();
  const pickBest = (els) => {
    let best = null, bestScore = -1;
    for (const el of els) {
      if (!el) continue;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) continue;
      const style = window.getComputedStyle(el);
      if (style.visibility === 'hidden' || style.display === 'none') continue;
      const label = norm(el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent);
      if (wantText) {
        const ok = exact ? label === wantText : (label === wantText || label.includes(wantText));
        if (!ok) continue;
      }
      if (wantRole) {
        const role = norm(el.getAttribute('role') || '');
        const tag = el.tagName.toLowerCase();
        const roleOk = role === wantRole || (wantRole === 'button' && (tag === 'button' || el.getAttribute('type') === 'submit')) || (wantRole === 'link' && tag === 'a');
        if (!roleOk) continue;
      }
      let score = 0;
      if (wantText && label === wantText) score += 6;
      if (['button', 'a', 'input'].includes(el.tagName.toLowerCase())) score += 3;
      if (el.getAttribute('role')) score += 2;
      if (el.getAttribute('onclick') || el.getAttribute('tabindex')) score += 1;
      score += Math.max(0, 2 - label.length / 60);
      if (score > bestScore) { best = el; bestScore = score; }
    }
    return best;
  };
  const describe = (el) => ({
    tag: el.tagName.toLowerCase(),
    text: clean(el.innerText || el.value || el.getAttribute('aria-label') || '').slice(0, 100),
    id: el.id || '',
    cls: String(el.className || '').slice(0, 120),
    href: el.href || '',
  });
  let el = null;
  if (target.startsWith('css=')) {
    el = document.querySelector(target.slice(4));
  } else if (target && /^[a-zA-Z0-9_.\-\[\]="'#>: ]+$/.test(target) && /[\[#.>]|^[a-z]+$/i.test(target) && (opts.allowSelector !== false)) {
    try { el = document.querySelector(target); } catch (_) {}
  }
  if (!el && (wantText || wantRole)) {
    const sels = 'button,a,[role="button"],[role="link"],[role="menuitem"],[role="tab"],[role="option"],input[type="submit"],input[type="button"],label,[onclick],[tabindex]';
    el = pickBest(Array.from(document.querySelectorAll(sels)));
    if (!el) {
      const all = Array.from(document.querySelectorAll('*')).filter((x) => {
        const tag = x.tagName.toLowerCase();
        return !['script', 'style', 'html', 'body', 'head'].includes(tag);
      });
      el = pickBest(all);
    }
  }
  if (!el) return { clicked: false };
  const info = describe(el);
  try { el.scrollIntoView({ block: 'center', inline: 'center' }); } catch (_) {}
  try {
    if (typeof el.focus === 'function') el.focus();
    el.click();
  } catch (e) {
    try { el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window })); } catch (_) { return { clicked: false, error: String(e) }; }
  }
  return { clicked: true, element: info };
}"""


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


def _run_subprocess_sync(
    cmd: list[str],
    *,
    timeout: int = 45,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    env = None
    if extra_env:
        env = os.environ.copy()
        env.update(extra_env)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        **_SUBPROCESS_KW,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


_SECRET_URL_PLACEHOLDER = "__XD_SECRET_URL__"


class _OneTimeSecretServer:
    """Ephemeral localhost loopback server delivering a secret once to ego-browser Node scripts."""

    def __init__(self, secret_value: str) -> None:
        self._secret = str(secret_value or "")
        self._token = secrets.token_urlsafe(24)
        self._consumed = False
        self._lock = threading.Lock()
        self._httpd: http.server.HTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""

    def __enter__(self) -> "_OneTimeSecretServer":
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                from urllib.parse import parse_qs, urlparse

                q = parse_qs(urlparse(self.path).query)
                tok = str((q.get("t") or [""])[0])
                with parent._lock:
                    ok = (not parent._consumed) and hmac.compare_digest(tok, parent._token)
                    if ok:
                        parent._consumed = True
                        body = parent._secret.encode("utf-8")
                    else:
                        body = b""
                self.send_response(200 if ok else 403)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def log_message(self, *_args: Any) -> None:
                pass

        self._httpd = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{port}/?t={self._token}"

        def _serve() -> None:
            httpd = self._httpd
            if httpd is not None:
                try:
                    httpd.serve_forever(poll_interval=0.15)
                except Exception:
                    pass

        self._thread = threading.Thread(target=_serve, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        with self._lock:
            self._consumed = True
            self._secret = ""
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass


def _dismiss_native_browser_bubbles_win32() -> dict[str, Any]:
    """Dismiss native Chromium/Ego Lite permission/save-password/toast bubbles via Win32 UIA (best-effort)."""
    dismissed: list[dict[str, Any]] = []
    if sys.platform != "win32":
        return {"supported": False, "dismissed": dismissed}
    try:
        from src.mcp.tools.desktop.service import (
            _click_xy_sync,
            _enum_windows_win32,
            _focus_hwnd_win32,
            _get_process_name,
            _inspect_uia_win32,
            _send_hotkey_sync,
        )

        wins = _enum_windows_win32()
        ego_wins = [w for w in wins if "ego" in str(w.get("process") or "").lower()]
        bubble_ctx_kw = (
            "notifikasi",
            "notification",
            "izinkan",
            "allow",
            "ingin",
            "wants to",
            "simpan sandi",
            "save password",
            "terjemahkan",
            "translate",
            "lokasi",
            "location",
            "kamera",
            "camera",
            "mikrofon",
            "microphone",
            "pulihkan",
            "restore",
            "default browser",
            "browser default",
            "unduh",
            "download",
        )
        dismiss_btn_kw = {
            "block",
            "blokir",
            "tolak",
            "deny",
            "don't allow",
            "jangan izinkan",
            "never",
            "tidak pernah",
            "no thanks",
            "tidak, terima kasih",
            "not now",
            "nanti saja",
            "nanti",
            "dismiss",
            "tutup",
            "close",
            "batal",
            "cancel",
        }

        for w in ego_wins[:4]:
            hwnd = int(w["hwnd"])
            title_low = str(w.get("title") or "").lower()
            items = _inspect_uia_win32(hwnd, limit=90)
            if not items:
                continue
            has_bubble_ctx = any(k in title_low for k in bubble_ctx_kw) or any(
                any(k in str(it.get("name") or "").lower() for k in bubble_ctx_kw)
                for it in items
            )
            if not has_bubble_ctx:
                continue
            for it in items:
                nm = str(it.get("name") or "").strip().lower()
                kind = str(it.get("type") or "").lower()
                if kind not in ("button", "menuitem", "link"):
                    continue
                if nm in dismiss_btn_kw or any(
                    nm == k or nm.startswith(k + " ") for k in ("block", "blokir", "tolak", "jangan izinkan", "don't allow", "tidak pernah", "nanti saja", "not now", "tutup notifikasi", "close bubble")
                ):
                    if _focus_hwnd_win32(hwnd):
                        time.sleep(0.08)
                        _click_xy_sync(int(it["x"]), int(it["y"]))
                        dismissed.append({"layer": "native_browser_uia", "label": it["name"], "window": w.get("title", "")[:60]})
                        time.sleep(0.12)
                        break

        # Also check stray Ego/Windows notification popups (small non-main popup dialogs)
        import ctypes

        user32 = ctypes.windll.user32
        fg_hwnd = int(user32.GetForegroundWindow() or 0)
        if fg_hwnd:
            pid = ctypes.c_uint(0)
            user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(pid))
            pname = _get_process_name(int(pid.value)).lower()
            if "ego" in pname:
                buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(fg_hwnd, buf, 256)
                tbuf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(fg_hwnd, tbuf, 256)
                if "Chrome_WidgetWin" in buf.value and not tbuf.value.strip():
                    _send_hotkey_sync("escape")
                    dismissed.append({"layer": "native_browser_escape", "label": "Escape popup window"})
    except Exception as exc:
        return {"supported": True, "dismissed": dismissed, "warning": str(exc)[:180]}
    return {"supported": True, "dismissed": dismissed}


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
        node_credential_resolver: Callable[[str, str], dict[str, Any] | None] | None = None,
    ) -> None:
        self._binary_override = binary_path
        self._cached_guide: str | None = None
        self._memory_service = memory_service
        self._output_dir = Path(output_dir) if output_dir is not None else None
        self._node_credential_resolver = node_credential_resolver

    def set_node_credential_resolver(
        self,
        resolver: Callable[[str, str], dict[str, Any] | None] | None,
    ) -> None:
        self._node_credential_resolver = resolver

    def _resolve_node_credential(self, nd_id: str = "", email: str = "") -> dict[str, str] | None:
        if self._node_credential_resolver is None:
            return None
        try:
            res = self._node_credential_resolver(str(nd_id or "").strip(), str(email or "").strip())
            if isinstance(res, dict) and (str(res.get("email") or "").strip() or str(res.get("password") or "")):
                return {
                    "nd_id": str(res.get("nd_id") or nd_id or "").strip(),
                    "email": str(res.get("email") or "").strip(),
                    "password": str(res.get("password") or ""),
                }
        except Exception as exc:
            logger.debug("node_credential_resolver skipped: %s", exc)
        return None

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

    def _data_dir(self) -> Path:
        data_dir = self._resolve_output_dir().parent / "Data"
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir

    def _active_space_file(self) -> Path:
        return self._data_dir() / "active_space.json"

    def _record_active_space(self, result: dict[str, Any], *, action: str = "") -> None:
        """Persist the space/tab most recently worked on so the Desktop preview can follow it."""
        if not isinstance(result, dict) or result.get("status") != "success":
            return
        space = str(result.get("space") or "").strip()
        if not space:
            return
        now = datetime.now(timezone.utc).astimezone()
        payload = {
            "space": space,
            "space_id": result.get("space_id"),
            "page_label": str(result.get("page_label") or "p1"),
            "url": str(result.get("url") or ""),
            "title": str(result.get("title") or ""),
            "action": action,
            "account_email": str(result.get("account_email") or ""),
            "profile_id": str(result.get("profile_id") or ""),
            "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "ts": now.timestamp(),
        }
        try:
            path = self._active_space_file()
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except Exception as exc:
            logger.debug("record_active_space skipped: %s", exc)

    def read_active_space(self) -> dict[str, Any] | None:
        try:
            path = self._active_space_file()
            if not path.is_file():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and str(data.get("space") or "").strip():
                return data
        except Exception:
            pass
        return None

    @staticmethod
    def _is_active_space_fresh(info: dict[str, Any] | None, *, ttl_seconds: int = _ACTIVE_SPACE_TTL_SECONDS) -> bool:
        if not info or not info.get("space"):
            return False
        try:
            ts = float(info.get("ts") or 0)
        except (TypeError, ValueError):
            return False
        if ts <= 0:
            return False
        now_ts = datetime.now(timezone.utc).timestamp()
        return 0 <= (now_ts - ts) <= ttl_seconds

    def _annotate_spaces_with_active(self, res: dict[str, Any]) -> dict[str, Any]:
        spaces = res.get("spaces")
        if not isinstance(spaces, list):
            return res
        active = self.read_active_space()
        fresh = self._is_active_space_fresh(active)
        active_space = str((active or {}).get("space") or "")
        active_id = (active or {}).get("space_id")
        for space in spaces:
            if not isinstance(space, dict):
                continue
            matched = bool(
                fresh
                and (
                    str(space.get("name") or "") == active_space
                    or (active_id is not None and str(space.get("id")) == str(active_id))
                )
            )
            space["is_active"] = matched
            if matched and active:
                space["last_active_at"] = str(active.get("updated_at") or "")
                space["active_page_label"] = str(active.get("page_label") or "")
                space["active_url"] = str(active.get("url") or "")
                space["active_title"] = str(active.get("title") or "")
                space["active_action"] = str(active.get("action") or "")
        if active:
            res["active_space"] = {**active, "is_active": bool(fresh)}
        else:
            res["active_space"] = None
        return res

    def sync_accounts_from_profiles(self, profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
        from src.utils.google_accounts import sync_profiles_into_registry

        return sync_profiles_into_registry(self._resolve_output_dir(), profiles)

    async def list_registered_accounts(self, *, refresh_profiles: bool = True) -> dict[str, Any]:
        from src.utils.google_accounts import account_space_name, load_accounts

        profiles: list[dict[str, Any]] = []
        if refresh_profiles:
            try:
                prof_res = await self.list_profiles()
                profiles = list(prof_res.get("profiles") or [])
            except Exception as exc:
                logger.debug("list_profiles skipped in ego.accounts: %s", exc)
        accounts = (
            self.sync_accounts_from_profiles(profiles)
            if profiles
            else load_accounts(self._resolve_output_dir())
        )
        profile_by_email = {
            str(p.get("email") or "").strip().lower(): p
            for p in profiles
            if isinstance(p, dict) and p.get("email")
        }
        for acc in accounts:
            prof = profile_by_email.get(str(acc.get("email") or "").strip().lower()) if profiles else None
            if prof is not None:
                acc["profile_available"] = True
                acc["ego_profile_id"] = str(prof.get("id") or prof.get("profile_id") or acc.get("ego_profile_id") or "")
            elif profiles:
                matches_live = any(
                    str(a.get("ego_profile_id") or "").strip()
                    == str(p.get("id") or p.get("profile_id") or "").strip()
                    and str(acc.get("email") or "").strip().lower() == str(p.get("email") or "").strip().lower()
                    for p in profiles
                    for a in [acc]
                )
                acc["profile_available"] = bool(matches_live)
            else:
                acc["profile_available"] = bool(acc.get("ego_profile_id"))
            acc["space_name"] = account_space_name(acc.get("email") or "")
        return {
            "status": "success",
            "count": len(accounts),
            "accounts": accounts,
            "default_account": next((a for a in accounts if a.get("is_default")), None),
            "hint": (
                "Gunakan ego.open(url=..., account='label atau email') agar XiaoZhi memakai profil Google "
                "yang benar. Daftarkan akun lewat Dashboard > Ego Lite > Akun Google Terdaftar."
            ),
        }

    def resolve_registered_account(self, query: str) -> dict[str, Any] | None:
        from src.utils.google_accounts import find_account

        return find_account(self._resolve_output_dir(), query)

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

    async def _run_mjs(
        self,
        script_body: str,
        *,
        timeout: int = 45,
        extra_env: dict[str, str] | None = None,
        secret_value: str = "",
    ) -> dict[str, Any]:
        exe = self._binary()
        script_dir = Path(tempfile.gettempdir()) / "xiaovox_ego_scripts"
        script_dir.mkdir(parents=True, exist_ok=True)
        script_file = script_dir / f"ego_{uuid.uuid4().hex[:12]}.mjs"

        def _exec_with_text(final_script: str) -> tuple[int, str, str]:
            script_file.write_text(final_script, encoding="utf-8")
            file_uri = script_file.resolve().as_uri()
            try:
                return _run_subprocess_sync(
                    [exe, "nodejs", "-e", f"await import('{file_uri}')"],
                    timeout=timeout,
                    extra_env=extra_env,
                )
            finally:
                try:
                    script_file.unlink(missing_ok=True)
                except OSError:
                    pass

        def _exec() -> tuple[int, str, str]:
            if secret_value:
                with _OneTimeSecretServer(secret_value) as sec_srv:
                    injected = script_body.replace(_SECRET_URL_PLACEHOLDER, sec_srv.url)
                    return _exec_with_text(injected)
            return _exec_with_text(script_body.replace(_SECRET_URL_PLACEHOLDER, ""))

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
        if res.get("status") == "success":
            self._annotate_spaces_with_active(res)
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
            self._record_active_space(res, action="focus_space")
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
        self._record_active_space(res, action="screenshot")
        return res

    async def import_profile(self, browser: str = "chrome", profile: str = "Default") -> dict[str, Any]:
        b = (browser or "").strip().lower()
        if b not in ("chrome", "edge", "brave"):
            raise ValueError("Browser harus salah satu dari: chrome, edge, brave.")
        prof = (profile or "Default").strip() or "Default"
        exe = self._binary()
        rc, out, err = await asyncio.to_thread(
            _run_subprocess_sync,
            [exe, "import", "--browser", b, "--profile", prof, "--no-default"],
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

    async def list_profiles(self) -> dict[str, Any]:
        """List Ego Lite browser profiles enriched with non-secret display names/emails from Local State."""
        script = (
            "const ps = await profiles();\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify({{ status: 'success', profiles: ps }}));\n"
        )
        res = await self._run_mjs(script, timeout=15)
        items = res.get("profiles") if isinstance(res.get("profiles"), list) else []

        # Read ONLY profile.info_cache display metadata (NEVER os_crypt/cookies/passwords).
        info_cache: dict[str, Any] = {}
        last_used_id = ""
        last_active_ids: list[str] = []
        try:
            from src.mcp.tools.skills.service import default_ego_user_data_dir

            ud = default_ego_user_data_dir()
            ls_path = (ud / "Local State") if ud else None
            if ls_path and ls_path.is_file():
                ls_data = json.loads(ls_path.read_text(encoding="utf-8", errors="ignore"))
                prof_sec = ls_data.get("profile") if isinstance(ls_data.get("profile"), dict) else {}
                raw_ic = prof_sec.get("info_cache", {})
                if isinstance(raw_ic, dict):
                    info_cache = raw_ic
                last_used_id = str(prof_sec.get("last_used") or "").strip()
                raw_la = prof_sec.get("last_active_profiles")
                if isinstance(raw_la, list):
                    last_active_ids = [str(x).strip() for x in raw_la if str(x).strip()]
        except Exception:
            pass

        enriched: list[dict[str, Any]] = []
        ego_emails_lower: set[str] = set()
        for p in items:
            pid = str(p.get("id") or "").strip()
            name = str(p.get("name") or pid).strip()
            meta = info_cache.get(pid) if isinstance(info_cache.get(pid), dict) else {}
            email = str(meta.get("user_name") or "").strip()
            active_time = float(meta.get("active_time") or 0) if meta.get("active_time") else 0.0
            if email:
                ego_emails_lower.add(email.lower())
            is_last = bool(
                (last_used_id and pid == last_used_id)
                or (not last_used_id and last_active_ids and pid == last_active_ids[0])
            )
            disp = email if email else f"{name} ({pid})"
            enriched.append(
                {
                    "id": pid,
                    "name": name,
                    "email": email,
                    "source": "ego",
                    "imported": True,
                    "isDefault": bool(p.get("isDefault")),
                    "is_last_used": is_last,
                    "active_time": active_time,
                    "display_label": disp,
                }
            )

        # Fallback: if Local State had no matching last_used entry, mark Ego's default profile.
        if enriched and not any(x["is_last_used"] for x in enriched):
            for x in enriched:
                if x["isDefault"]:
                    x["is_last_used"] = True
                    break

        enriched.sort(
            key=lambda x: (
                not x["is_last_used"],
                not x["isDefault"],
                not bool(x["email"]),
                -x["active_time"],
                x["display_label"].lower(),
            )
        )
        last_used_profile = next((x for x in enriched if x["is_last_used"]), None) or (enriched[0] if enriched else None)

        # Also list Google-signed-in browser profiles via Ego Lite's official `import list` (display metadata only).
        chrome_profiles: list[dict[str, Any]] = []
        seen_ext_emails: set[str] = set()
        try:
            exe = self._binary()
            rc, out, err = await asyncio.to_thread(
                _run_subprocess_sync, [exe, "import", "list"], timeout=10
            )
            if rc == 0:
                raw_imp = json.loads((out or err).strip())
                sources = raw_imp.get("browser_sources") or []
                priority = {"chrome": 0, "edge": 1, "brave": 2}
                sources_sorted = sorted(
                    [s for s in sources if str(s.get("browser_source") or "").lower() in priority],
                    key=lambda s: priority[str(s.get("browser_source") or "").lower()],
                )
                for src in sources_sorted:
                    b_name = str(src.get("browser_source") or "").lower()
                    for cp in src.get("profiles") or []:
                        c_email = str(cp.get("email") or "").strip()
                        if not c_email:
                            continue
                        low_email = c_email.lower()
                        if low_email in seen_ext_emails:
                            continue
                        seen_ext_emails.add(low_email)
                        already = low_email in ego_emails_lower
                        c_dir = str(cp.get("dir_name") or "").strip()
                        c_name = str(cp.get("display_name") or c_dir).strip()
                        chrome_profiles.append(
                            {
                                "id": c_dir,
                                "name": c_name,
                                "email": c_email,
                                "browser": b_name,
                                "source": b_name,
                                "imported": already,
                                "display_label": c_email,
                            }
                        )
        except Exception:
            pass

        return {
            "status": "success" if res.get("status") == "success" else "error",
            "profiles": enriched,
            "last_used_profile": last_used_profile,
            "chrome_profiles": chrome_profiles,
            "message": res.get("message", ""),
        }

    async def open_url(
        self,
        url: str,
        *,
        space: str = _DEFAULT_SPACE,
        profile_id: str = "",
        account: str = "",
        page_label: str = "p1",
        new_tab: bool = False,
        reuse_existing: bool = True,
        bring_to_front: bool = True,
        snapshot_scope: str = "only_within_viewport",
        strict_space: bool = False,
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
        pid_clean = (profile_id or "").strip()
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        resolved_account: dict[str, Any] | None = None
        acct_clean = (account or "").strip()
        account_source = "explicit" if acct_clean else ""
        if not acct_clean and not pid_clean and raw_url.startswith(("http://", "https://")):
            from src.utils.google_accounts import find_site_account

            mapped_site = find_site_account(self._resolve_output_dir(), raw_url)
            if mapped_site and mapped_site.get("email"):
                acct_clean = str(mapped_site.get("email") or "")
                account_source = "learned_domain"
        if acct_clean:
            from src.utils.google_accounts import account_space_name

            resolved_account = self.resolve_registered_account(acct_clean)
            if resolved_account is None:
                return {
                    "status": "error",
                    "message": (
                        f"Akun Google '{acct_clean}' belum terdaftar di XiaoDesk. "
                        "Daftarkan dulu di Dashboard > Ego Lite > Akun Google Terdaftar, atau panggil ego.accounts."
                    ),
                }
            if not str(resolved_account.get("ego_profile_id") or "").strip():
                try:
                    prof_res = await self.list_profiles()
                    self.sync_accounts_from_profiles(list(prof_res.get("profiles") or []))
                    resolved_account = self.resolve_registered_account(acct_clean) or resolved_account
                except Exception as exc:
                    logger.debug("Profile refresh for account skipped: %s", exc)
            acct_pid = str(resolved_account.get("ego_profile_id") or "").strip()
            if not acct_pid:
                return {
                    "status": "error",
                    "message": (
                        f"Akun Google '{resolved_account.get('email')}' belum punya profil Ego Lite. "
                        "Impor profilnya dulu di Dashboard > Akun Google / Sinkron Chrome, lalu coba lagi."
                    ),
                }
            pid_clean = acct_pid
            if not strict_space and (sp == _DEFAULT_SPACE or not sp):
                sp = account_space_name(str(resolved_account.get("email") or ""))
        elif not strict_space and pid_clean and sp == _DEFAULT_SPACE:
            slug = re.sub(r"[^a-z0-9]+", "-", pid_clean.lower()).strip("-") or "acct"
            sp = f"xiaodesk-{slug}"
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
            f"const reqProfileId = {json.dumps(pid_clean)};\n"
            f"const strictSpace = {json.dumps(bool(strict_space))};\n"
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
            "  if (!reqProfileId && !strictSpace) {\n"
            "    for (const s of spaces) {\n"
            "      if (primary && s.id === primary.id) continue;\n"
            "      if (s.ownership !== 'user') {\n"
            "        candidates.push({ entry: s, mustCheck: true });\n"
            "      } else if (_titleHintMatches(s.recentTabTitles, hintWords)) {\n"
            "        candidates.push({ entry: s, mustCheck: false });\n"
            "      }\n"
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
            "  task = existingTarget ? await _activateEntry(existingTarget) : (reqProfileId ? await createTaskSpace(spName, { profileId: reqProfileId }) : await createTaskSpace(spName));\n"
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
            "  profile_id: reqProfileId,\n"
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
        if res.get("status") == "success" and resolved_account is not None:
            res["account"] = {
                "email": str(resolved_account.get("email") or ""),
                "label": str(resolved_account.get("label") or ""),
                "ego_profile_id": pid_clean,
            }
            res["account_email"] = res["account"]["email"]
            res["account_source"] = account_source or "explicit"
            res["profile_id"] = pid_clean
            if str(res.get("url") or "").startswith(("http://", "https://")):
                try:
                    from src.utils.google_accounts import record_site_account

                    record_site_account(
                        self._resolve_output_dir(),
                        str(res.get("url") or ""),
                        str(res["account"]["email"]),
                        source="explicit_account" if account_source == "explicit" else "learned_domain",
                        label=str(res["account"]["label"] or ""),
                    )
                except Exception as exc:
                    logger.debug("record_site_account skipped: %s", exc)
        self._record_active_space(res, action="open_url")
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
        self._record_active_space(res, action="snapshot")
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
        res = await self._run_mjs(script, timeout=30)
        self._record_active_space(res, action="inspect_dom")
        return res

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
            "    hint: (String(err && err.message ? err.message : err).toLowerCase().includes('dialog') || String(err && err.message ? err.message : err).toLowerCase().includes('intercept')) ? 'Halaman terhalang popup/notifikasi — panggil ego.dismiss_notifications(space=..., page_label=...) lalu ulangi!' : 'Gunakan @ref terbaru di snapshot ini, selector text=.../css=.../loc=role:..., atau panggil ego.inspect_dom untuk menemukan selector CSS tombol kecil/ikon/tersembunyi.',\n"
            "  };\n"
            f"  console.log({json.dumps(_MARKER)} + JSON.stringify(errResult));\n"
            "}\n"
        )
        res = await self._run_mjs(script, timeout=45)
        self._record_active_space(res, action="act")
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
        self._record_active_space(res, action="batch")
        return _apply_snapshot_paging(res, max_chars=_COMPACT_SNAPSHOT_CHARS)

    async def read_text(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        limit: int = 8000,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Read clean visible page text (paginated) instead of a huge ARIA snapshot."""
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            "const payload = await page.evaluate(() => {\n"
            "  const body = document.body;\n"
            "  let text = body ? (body.innerText || body.textContent || '') : '';\n"
            "  text = String(text).replace(/[ \\t]+/g, ' ').replace(/\\n{3,}/g, '\\n\\n').trim();\n"
            "  return { text, url: location.href || '', title: document.title || '' };\n"
            "});\n"
            "const result = Object.assign({ status: 'success', space: task.name, page_label: page.label }, payload);\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        res = await self._run_mjs(script, timeout=30)
        if res.get("status") == "success":
            text = str(res.get("text") or "")
            total = len(text)
            off = max(0, int(offset or 0))
            cap = max(200, min(int(limit or 8000), 40000))
            res["text"] = text[off : off + cap]
            res["text_total_chars"] = total
            res["offset"] = off
            res["truncated"] = off + cap < total
            res["next_offset"] = (off + cap) if res["truncated"] else None
            self._record_active_space(res, action="read_text")
        return res

    async def extract(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        what: str = "links",
        query: str = "",
        limit: int = 40,
    ) -> dict[str, Any]:
        """Extract structured data from the page: links | tables | list | headings | inputs | all."""
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        kind = (what or "links").strip().lower()
        cap = max(1, min(int(limit or 40), 200))
        opts = {"limit": cap}
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            f"const payload = await page.evaluate({_EXTRACT_FN_JS}, {json.dumps(opts)});\n"
            "const result = Object.assign({ status: 'success', space: task.name, page_label: page.label, url: await page.url(), title: await page.title() }, payload);\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        res = await self._run_mjs(script, timeout=30)
        if res.get("status") != "success":
            return res
        q = str(query or "").strip().lower()

        def _hit(val: str) -> bool:
            return (not q) or (q in val.lower())

        headings = [h for h in (res.get("headings") or []) if isinstance(h, str) and _hit(h)]
        links = [l for l in (res.get("links") or []) if isinstance(l, dict) and (_hit(str(l.get("text") or "")) or _hit(str(l.get("href") or "")))]
        list_items = [t for t in (res.get("list_items") or []) if isinstance(t, str) and _hit(t)]
        inputs = [i for i in (res.get("inputs") or []) if isinstance(i, dict) and (_hit(str(i.get("name") or "")) or _hit(str(i.get("placeholder") or "")) or _hit(str(i.get("aria") or "")) or _hit(str(i.get("type") or "")))]
        tables_out = []
        for tb in res.get("tables") or []:
            rows = tb.get("rows") if isinstance(tb, dict) else None
            if not isinstance(rows, list):
                continue
            if q:
                matched_rows = [r for r in rows if isinstance(r, list) and any(q in str(c).lower() for c in r)]
                if not matched_rows:
                    continue
                rows = matched_rows
            tables_out.append({"rows": rows[:80]})

        sections = {
            "headings": headings[:cap],
            "links": links[:cap],
            "tables": tables_out[:10],
            "list_items": list_items[:cap],
            "inputs": inputs[:cap],
        }
        if kind == "all":
            items: Any = sections
        elif kind in ("list", "list_items", "listitem"):
            items = [{"text": t} for t in sections["list_items"]]
        elif kind == "tables":
            items = sections["tables"]
        elif kind == "headings":
            items = [{"text": t} for t in sections["headings"]]
        elif kind == "inputs":
            items = sections["inputs"]
        else:
            items = sections["links"]
        res["what"] = kind
        res["query"] = query
        res["items"] = items
        res["sections"] = sections
        res["count"] = len(items) if isinstance(items, list) else sum(len(v) for v in items.values())
        for key in ("headings", "links", "tables", "list_items", "inputs"):
            res.pop(key, None)
        self._record_active_space(res, action="extract")
        return res

    async def wait_for(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        text: str = "",
        selector: str = "",
        url: str = "",
        timeout_ms: int = 10000,
    ) -> dict[str, Any]:
        """Wait until text appears, selector exists, or URL matches (returns matched/timed_out)."""
        need_text = str(text or "").strip()
        need_selector = str(selector or "").strip()
        need_url = str(url or "").strip()
        if not need_text and not need_selector and not need_url:
            raise ValueError("Isi salah satu: 'text', 'selector', atau 'url' untuk ditunggu.")
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        tmo = max(500, min(int(timeout_ms or 10000), 60000))
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            f"const waitOpts = {json.dumps({'text': need_text, 'selector': need_selector, 'url': need_url, 'timeout': tmo})};\n"
            "const out = { status: 'success', space: task.name, page_label: page.label, text_matched: false, selector_matched: false, url_matched: false, timed_out: false };\n"
            "try {\n"
            "  if (waitOpts.selector) {\n"
            "    await page.waitForSelector(waitOpts.selector, { timeout: waitOpts.timeout });\n"
            "    out.selector_matched = true;\n"
            "  }\n"
            "} catch (_) { out.timed_out = true; out.selector_matched = false; }\n"
            "try {\n"
            "  if (waitOpts.url) {\n"
            "    await page.waitForURL(waitOpts.url, { timeout: waitOpts.timeout });\n"
            "    out.url_matched = true;\n"
            "  }\n"
            "} catch (_) { out.timed_out = true; out.url_matched = false; }\n"
            "if (waitOpts.text) {\n"
            "  const needle = waitOpts.text.toLowerCase();\n"
            "  const deadline = Date.now() + waitOpts.timeout;\n"
            "  while (Date.now() < deadline) {\n"
            "    const bodyText = String(await page.evaluate(() => document.body ? (document.body.innerText || document.body.textContent || '') : ''));\n"
            "    if (bodyText.toLowerCase().includes(needle)) { out.text_matched = true; break; }\n"
            "    await new Promise((r) => setTimeout(r, 300));\n"
            "  }\n"
            "  if (!out.text_matched) out.timed_out = true;\n"
            "}\n"
            "out.url = await page.url();\n"
            "out.title = await page.title();\n"
            "out.matched = (!waitOpts.text || out.text_matched) && (!waitOpts.selector || out.selector_matched) && (!waitOpts.url || out.url_matched);\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(out));\n"
        )
        res = await self._run_mjs(script, timeout=max(25, tmo // 1000 + 20))
        if res.get("status") == "success":
            self._record_active_space(res, action="wait_for")
        return res

    async def click(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        target: str = "",
        text: str = "",
        role: str = "",
        exact: bool = False,
        timeout_ms: int = 8000,
        snapshot_after: bool = True,
    ) -> dict[str, Any]:
        """Smart click: finds by CSS/link text/button text/role, scrolls into view, clicks (JS-safe), retries until timeout."""
        if not str(target or "").strip() and not str(text or "").strip() and not str(role or "").strip():
            raise ValueError("Isi 'text' (label tombol/link), 'role', atau 'target' (css=...) untuk diklik.")
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        tmo = max(500, min(int(timeout_ms or 8000), 30000))
        opts = {
            "target": str(target or "").strip(),
            "text": str(text or "").strip(),
            "role": str(role or "").strip(),
            "exact": bool(exact),
        }
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            f"const clickOpts = {json.dumps(opts)};\n"
            f"const deadline = Date.now() + {tmo};\n"
            "let last = { clicked: false };\n"
            "while (Date.now() < deadline) {\n"
            f"  last = await page.evaluate({_CLICK_FN_JS}, clickOpts);\n"
            "  if (last && last.clicked) break;\n"
            "  await new Promise((r) => setTimeout(r, 300));\n"
            "}\n"
            "await new Promise((r) => setTimeout(r, 300));\n"
            f"const snap = {json.dumps(bool(snapshot_after))} ? await page.snapshot({{ scope: 'only_within_viewport' }}) : '';\n"
            "const result = {\n"
            "  status: 'success',\n"
            "  clicked: !!(last && last.clicked),\n"
            "  element: last && last.element ? last.element : null,\n"
            "  space: task.name,\n"
            "  page_label: page.label,\n"
            "  url: await page.url(),\n"
            "  title: await page.title(),\n"
            "  snapshot: snap,\n"
            "};\n"
            "if (!result.clicked) result.message = 'Elemen tidak ditemukan dalam batas waktu — cek dengan ego.inspect_dom(query=...) atau ego.read_text.';\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        res = await self._run_mjs(script, timeout=max(25, tmo // 1000 + 20))
        if res.get("status") == "success":
            self._record_active_space(res, action="click")
            return _apply_snapshot_paging(res, max_chars=_COMPACT_SNAPSHOT_CHARS)
        return res

    async def dialog(
        self,
        *,
        action: str = "accept",
        prompt_text: str = "",
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
    ) -> dict[str, Any]:
        """Handle an open JavaScript alert/confirm/prompt dialog (accept or dismiss)."""
        act = (action or "accept").strip().lower()
        if act in ("accept", "ok", "ya", "terima"):
            act = "accept"
        elif act in ("dismiss", "cancel", "batal", "tolak"):
            act = "dismiss"
        else:
            raise ValueError("action harus 'accept' atau 'dismiss'.")
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        text_json = json.dumps(str(prompt_text or ""))
        if act == "accept":
            action_js = f"const handled = await page.acceptDialog({text_json});"
        else:
            action_js = "const handled = await page.dismissDialog();"
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            "let ok = false; let errMsg = '';\n"
            "try {\n"
            f"  {action_js}\n"
            "  ok = true;\n"
            "} catch (e) { errMsg = String(e && e.message ? e.message : e); }\n"
            "const result = { status: ok ? 'success' : 'error', handled: ok, action: " + json.dumps(act) + ", message: ok ? 'Dialog ditangani.' : ('Tidak ada dialog atau gagal ditangani: ' + errMsg), space: task.name, page_label: page.label, url: await page.url(), title: await page.title() };\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        return await self._run_mjs(script, timeout=20)

    async def upload_file(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        target: str = "",
        path: str = "",
    ) -> dict[str, Any]:
        """Set a local file on an <input type=file> / custom upload control (optionally by css selector)."""
        raw_path = str(path or "").strip()
        if not raw_path:
            raise ValueError("Parameter 'path' (path file lokal) wajib diisi.")
        p = Path(os.path.expandvars(os.path.expanduser(raw_path)))
        if not p.is_absolute():
            p = self._resolve_output_dir() / p
        p = p.resolve()
        if not p.is_file():
            raise ValueError(f"File yang akan diupload tidak ditemukan: {p}")
        sel = str(target or "").strip() or "input[type=file]"
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        posix_path = str(p).replace("\\", "/")
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            f"const selector = {json.dumps(sel)};\n"
            f"const filePath = {json.dumps(posix_path)};\n"
            "let ok = false; let errMsg = '';\n"
            "try {\n"
            "  await page.setInputFiles(selector, [filePath]);\n"
            "  ok = true;\n"
            "} catch (e) { errMsg = String(e && e.message ? e.message : e); }\n"
            "const result = {\n"
            "  status: ok ? 'success' : 'error',\n"
            "  uploaded: ok,\n"
            "  path: filePath,\n"
            "  target: selector,\n"
            "  message: ok ? ('File diupload: ' + filePath) : ('Upload gagal: ' + errMsg + ' — cek input file lewat ego.extract(what=\\'inputs\\') atau klik tombol pemicu dulu.'),\n"
            "  space: task.name,\n"
            "  page_label: page.label,\n"
            "  url: await page.url(),\n"
            "  title: await page.title(),\n"
            "};\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        res = await self._run_mjs(script, timeout=30)
        if res.get("status") == "success":
            self._record_active_space(res, action="upload_file")
        return res

    async def download(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        target: str = "",
        filename: str = "",
        timeout_ms: int = 30000,
    ) -> dict[str, Any]:
        """Click target to trigger a download and save it into Output/Downloads/."""
        trig = str(target or "").strip()
        if not trig:
            raise ValueError("Parameter 'target' (selector/tombol yang memicu download) wajib diisi.")
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        dl_dir = self._resolve_output_dir() / "Downloads"
        dl_dir.mkdir(parents=True, exist_ok=True)
        out_dir_posix = str(dl_dir).replace("\\", "/")
        tmo = max(1000, min(int(timeout_ms or 30000), 120000))
        t_start = time.time()
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            f"const outDir = {json.dumps(out_dir_posix)};\n"
            f"const wantName = {json.dumps(str(filename or '').strip())};\n"
            "let result = { status: 'error', downloaded: false, message: '' };\n"
            "try {\n"
            f"  const dlPromise = page.waitForEvent('download', {{ timeout: {tmo} }});\n"
            f"  await page.click({json.dumps(trig)});\n"
            "  const dl = await dlPromise;\n"
            "  const suggested = dl.suggestedFilename ? dl.suggestedFilename() : 'download.bin';\n"
            "  const rawName = wantName || suggested;\n"
            "  const safeName = String(rawName).replace(/[^a-zA-Z0-9._-]+/g, '_').replace(/^[._]+/, '') || 'download.bin';\n"
            "  const dest = outDir + '/' + safeName;\n"
            "  await dl.saveAs(dest);\n"
            "  result = { status: 'success', downloaded: true, path: dest, filename: safeName, suggested_filename: suggested, url: dl.url ? dl.url() : '' };\n"
            "} catch (e) { result.message = String(e && e.message ? e.message : e); }\n"
            "result.space = task.name; result.page_label = page.label; result.page_url = await page.url(); result.title = await page.title();\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        res = await self._run_mjs(script, timeout=max(30, tmo // 1000 + 20))
        if res.get("status") != "success":
            # Fallback: Chrome/Ego Lite sometimes saves directly to user Downloads without firing Playwright download event
            user_dl = Path.home() / "Downloads"
            newest: Path | None = None
            newest_m = t_start - 1.5
            for folder in (dl_dir, user_dl):
                if not folder.is_dir():
                    continue
                try:
                    for item in folder.iterdir():
                        if not item.is_file() or item.suffix.lower() in (".crdownload", ".tmp", ".part"):
                            continue
                        mt = item.stat().st_mtime
                        if mt >= newest_m:
                            newest_m = mt
                            newest = item
                except OSError:
                    pass
            if newest is not None:
                res = {
                    **res,
                    "status": "success",
                    "downloaded": True,
                    "path": str(newest),
                    "filename": newest.name,
                    "saved_in": "downloads_fallback",
                    "message": f"File tersimpan otomatis di {newest}",
                }
        if res.get("status") == "success":
            res["url"] = res.get("page_url") or res.get("url") or ""
            self._record_active_space(res, action="download")
        return res

    async def tabs(
        self,
        *,
        action: str = "list",
        space: str = _DEFAULT_SPACE,
        tab_label: str = "",
        url: str = "",
    ) -> dict[str, Any]:
        """Manage tabs in an Ego Lite space: list | new | switch | close."""
        act = (action or "list").strip().lower()
        if act not in ("list", "new", "switch", "close"):
            raise ValueError("action harus salah satu dari: list | new | switch | close.")
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = str(tab_label or "").strip()
        if act in ("switch", "close") and not lbl:
            raise ValueError("Parameter 'tab_label' (mis. p1/p2) wajib diisi untuk switch/close.")
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const act = {json.dumps(act)};\n"
            f"const tabLabel = {json.dumps(lbl)};\n"
            f"const targetUrl = {json.dumps(str(url or '').strip())};\n"
            "let out = { status: 'success', action: act, space: task.name };\n"
            "if (act === 'list') {\n"
            "  const tabs = await task.tabs();\n"
            "  const pages = await task.pages();\n"
            "  out.tabs = tabs.map((t) => ({ label: t.label || '', title: t.title || '', url: t.url || '', active: !!t.active, openedBy: t.openedBy || '' }));\n"
            "  out.page_labels = pages.map((p) => p.label);\n"
            "  const active = tabs.find((t) => t.active) || tabs[0] || null;\n"
            "  out.url = active ? (active.url || '') : '';\n"
            "  out.title = active ? (active.title || '') : '';\n"
            "} else if (act === 'new') {\n"
            "  const p = await task.newPage();\n"
            "  if (targetUrl) await p.goto(targetUrl);\n"
            "  out.page_label = p.label || '';\n"
            "  out.url = await p.url();\n"
            "  out.title = await p.title();\n"
            "  out.message = 'Tab baru dibuat' + (targetUrl ? (' dan membuka ' + targetUrl) : '') + '.';\n"
            "} else if (act === 'switch') {\n"
            "  const pages = await task.pages();\n"
            "  const p = pages.find((x) => x.label === tabLabel);\n"
            "  if (!p) { out = { status: 'error', message: 'Tab ' + tabLabel + ' tidak ditemukan. Panggil ego.tabs(action=\\'list\\') dulu.' }; }\n"
            "  else { await _focusTarget(task, p); out.page_label = p.label; out.url = await p.url(); out.title = await p.title(); out.message = 'Fokus ke tab ' + p.label + '.'; }\n"
            "} else if (act === 'close') {\n"
            "  const pages = await task.pages();\n"
            "  const p = pages.find((x) => x.label === tabLabel);\n"
            "  if (!p) { out = { status: 'error', message: 'Tab ' + tabLabel + ' tidak ditemukan.' }; }\n"
            "  else { await p.close(); const left = await task.tabs(); out.closed = tabLabel; out.remaining_tabs = left.map((t) => t.label || ''); out.message = 'Tab ' + tabLabel + ' ditutup.'; }\n"
            "}\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(out));\n"
        )
        res = await self._run_mjs(script, timeout=30)
        if res.get("status") == "success" and act in ("new", "switch"):
            self._record_active_space(res, action="tabs")
        return res

    async def state(self, *, space: str = "", page_label: str = "") -> dict[str, Any]:
        """Return a lightweight context summary (active space, tabs, url/title) without a full snapshot."""
        active = self.read_active_space()
        fresh = self._is_active_space_fresh(active)
        sp = str(space or "").strip()
        if not sp:
            sp = str(active.get("space") or "") if (fresh and active) else ""
        if not sp:
            sp = _DEFAULT_SPACE
        lbl = str(page_label or "").strip()
        if not lbl and fresh and active and str(active.get("space") or "") == sp:
            lbl = str(active.get("page_label") or "p1")
        lbl = lbl or "p1"
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            "const spaces = await listTaskSpaces();\n"
            f"const spTarget = {json.dumps(sp)};\n"
            "const entry = _resolveSpaceEntry(spaces, spTarget);\n"
            "let out = { status: 'success', space: spTarget, exists: !!entry };\n"
            "if (!entry) {\n"
            f"  out.message = {json.dumps('Space belum aktif. Panggil ego.open(url=..., space=' + chr(39) + sp + chr(39) + ') atau ego.focus_space.')};\n"
            "  out.open_spaces = spaces.map((s) => ({ id: s.id, name: s.name || '', ownership: s.ownership || '' }));\n"
            "} else {\n"
            "  const task = await _activateEntry(entry);\n"
            "  const tabs = await task.tabs();\n"
            "  const pages = await task.pages();\n"
            f"  const wantLabel = {json.dumps(lbl)};\n"
            "  let page = pages.find((p) => p.label === wantLabel) || pages.find((p) => p.label === (tabs.find((t) => t.active) || {}).label) || pages[0] || null;\n"
            "  out.space = task.name || String(task.spaceId);\n"
            "  out.page_label = page ? page.label : '';\n"
            "  out.url = page ? await page.url() : '';\n"
            "  out.title = page ? await page.title() : '';\n"
            "  out.page_labels = pages.map((p) => p.label);\n"
            "  out.tabs = tabs.map((t) => ({ label: t.label || '', title: t.title || '', url: t.url || '', active: !!t.active, openedBy: t.openedBy || '' }));\n"
            "}\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(out));\n"
        )
        res = await self._run_mjs(script, timeout=20)
        res["active_space"] = {**active, "is_active": bool(fresh)} if active else None
        return res

    async def account_for(self, target: str) -> dict[str, Any]:
        """Return the learned/registered Google account for a domain or URL."""
        from src.utils.google_accounts import account_space_name, find_account, find_site_account

        mapped = find_site_account(self._resolve_output_dir(), target)
        if mapped:
            acc = find_account(self._resolve_output_dir(), mapped.get("email") or "") or {}
            email = str(mapped.get("email") or acc.get("email") or "")
            return {
                "status": "success",
                "found": True,
                "source": mapped.get("source") or "learned_domain",
                "domain": mapped.get("domain") or "",
                "email": email,
                "label": mapped.get("label") or acc.get("label") or "",
                "ego_profile_id": acc.get("ego_profile_id") or "",
                "space_name": account_space_name(email) if email else "",
                "hint": f"Panggil ego.open(url=..., account='{mapped.get('label') or email}') agar memakai akun ini.",
            }
        return {
            "status": "success",
            "found": False,
            "message": "Belum ada mapping domain→akun yang dipelajari. Panggil ego.history_insights(query=...) atau daftarkan akun di ego.accounts.",
        }

    async def session_check(self, *, space: str = "", page_label: str = "") -> dict[str, Any]:
        """Heuristic check whether the current tab is logged in, on a login wall, or CAPTCHA-blocked."""
        active = self.read_active_space()
        fresh = self._is_active_space_fresh(active)
        sp = str(space or "").strip() or (str(active.get("space") or "") if (fresh and active) else "") or _DEFAULT_SPACE
        lbl = str(page_label or "").strip() or (str(active.get("page_label") or "p1") if (fresh and active) else "p1")
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            "const payload = await page.evaluate(() => {\n"
            "  const text = String(document.body ? (document.body.innerText || document.body.textContent || '') : '').replace(/\\s+/g, ' ').slice(0, 6000);\n"
            "  const hasPassword = !!document.querySelector('input[type=\"password\"]');\n"
            "  const labels = Array.from(document.querySelectorAll('button,a,[role=\"button\"],[role=\"link\"]')).map((e) => (e.innerText || e.getAttribute('aria-label') || e.textContent || '').trim().toLowerCase());\n"
            "  const googleBtn = labels.some((t) => t && t.includes('google') && (t.includes('masuk') || t.includes('login') || t.includes('sign in') || t.includes('continue') || t.includes('lanjut')));\n"
            "  const bareLoginBtn = labels.some((t) => t === 'login' || t === 'log in' || t === 'sign in' || t === 'masuk');\n"
            "  const emailMatch = text.match(/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\\.[a-zA-Z]{2,}/);\n"
            "  return { title: document.title || '', url: location.href || '', text, hasPassword, googleBtn, bareLoginBtn, email: emailMatch ? emailMatch[0].toLowerCase() : '' };\n"
            "});\n"
            "const result = Object.assign({ status: 'success', space: task.name, page_label: page.label }, payload);\n"
            f"console.log({json.dumps(_MARKER)} + JSON.stringify(result));\n"
        )
        res = await self._run_mjs(script, timeout=30)
        if res.get("status") != "success":
            return res
        import re as _re

        url = str(res.get("url") or "").lower()
        text = str(res.get("text") or "").lower()
        combined = f"{res.get('title','').lower()} {text}"
        captcha_kw = ("recaptcha", "hcaptcha", "cloudflare turnstile", "verify you are human", "bukan robot", "verifikasi bahwa anda manusia")
        login_kw = (
            "masuk dengan google", "login dengan google", "sign in with google", "continue with google",
            "lanjutkan dengan google", "masukkan kata sandi", "enter your password", "lupa kata sandi",
            "forgot password", "kata sandi", "password", "untuk menyimpan aktivitas", "sign in to save",
            "masuk untuk menyimpan",
        )
        login_url = bool(_re.search(r"(/login\b|/signin\b|/sign-in\b|/auth\b|/sso\b|accounts\.google\.com)", url))
        bare_login = bool(res.get("bareLoginBtn")) and not str(res.get("email") or "").strip()
        if any(k in combined for k in captcha_kw):
            state, logged_in, reason = "captcha_blocked", False, "Terdeteksi CAPTCHA / verifikasi manusia."
        elif login_url or res.get("hasPassword") or bare_login or any(k in combined for k in login_kw):
            state, logged_in, reason = "needs_login", False, "Halaman tampak belum login / mode tamu (tombol Login terlihat)."
        else:
            state, logged_in, reason = "logged_in", True, "Tidak terdeteksi dinding login; sesi tampak aktif (heuristik)."
        res["logged_in"] = logged_in
        res["state"] = state
        res["reason"] = reason
        res["detected_email"] = str(res.get("email") or "")
        res["has_google_login_button"] = bool(res.get("googleBtn"))
        res["has_login_button"] = bool(res.get("googleBtn") or res.get("bareLoginBtn"))
        res["has_password_input"] = bool(res.get("hasPassword"))
        res.pop("text", None)
        self._record_active_space(res, action="session_check")
        return res

    async def _fill_secret_password_and_submit(
        self,
        *,
        space: str,
        page_label: str,
        email: str = "",
        password: str = "",
    ) -> dict[str, Any]:
        """Inject per-node hidden password strictly via one-time loopback secret fetch (never in disk scripts/logs/AI)."""
        tmo = 10000
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(space)});\n"
            f"const page = await _pickPage(task, {json.dumps(page_label)});\n"
            f"const loginEmail = {json.dumps(email)};\n"
            f"const _secretUrl = {json.dumps(_SECRET_URL_PLACEHOLDER)};\n"
            "let loginSecret = '';\n"
            "if (_secretUrl && _secretUrl.startsWith('http://')) {\n"
            "  try { const _sr = await fetch(_secretUrl); if (_sr.ok) loginSecret = await _sr.text(); } catch (_) {}\n"
            "}\n"
            "const fillVisible = async (selectors, val, isSecret) => {\n"
            "  if (!val) return false;\n"
            "  for (const sel of selectors) {\n"
            "    try {\n"
            "      const ok = await page.evaluate((s, v) => {\n"
            "        const els = Array.from(document.querySelectorAll(s));\n"
            "        for (const el of els) {\n"
            "          const r = el.getBoundingClientRect();\n"
            "          if (r.width <= 0 || r.height <= 0 || el.disabled || el.readOnly) continue;\n"
            "          el.focus();\n"
            "          const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');\n"
            "          if (desc && desc.set) desc.set.call(el, v); else el.value = v;\n"
            "          el.dispatchEvent(new Event('input', { bubbles: true }));\n"
            "          el.dispatchEvent(new Event('change', { bubbles: true }));\n"
            "          return true;\n"
            "        }\n"
            "        return false;\n"
            "      }, sel, val);\n"
            "      if (ok) return true;\n"
            "    } catch (_) {}\n"
            "  }\n"
            "  return false;\n"
            "};\n"
            "const clickSubmit = async () => {\n"
            "  return await page.evaluate(() => {\n"
            "    const cands = Array.from(document.querySelectorAll('#passwordNext button, #passwordNext, #identifierNext button, #identifierNext, button[type=\"submit\"], input[type=\"submit\"], button, [role=\"button\"]'));\n"
            "    for (const el of cands) {\n"
            "      const r = el.getBoundingClientRect();\n"
            "      if (r.width <= 0 || r.height <= 0) continue;\n"
            "      const id = String(el.id || '').toLowerCase();\n"
            "      const txt = String(el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().toLowerCase();\n"
            "      if (id.includes('passwordnext') || id.includes('identifiernext') || el.type === 'submit' || txt === 'berikutnya' || txt === 'next' || txt === 'masuk' || txt === 'login' || txt === 'sign in' || txt === 'lanjut') {\n"
            "        try { el.scrollIntoView({ block: 'center' }); } catch (_) {}\n"
            "        el.click();\n"
            "        return txt || id || 'submit';\n"
            "      }\n"
            "    }\n"
            "    return '';\n"
            "  });\n"
            "};\n"
            "const emailFilled = await fillVisible(['#identifierId', 'input[type=\"email\"]', 'input[name*=\"email\" i]', 'input[name*=\"user\" i]'], loginEmail, false);\n"
            "let hasPwNow = await page.evaluate(() => !!Array.from(document.querySelectorAll('input[type=\"password\"]')).find((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; }));\n"
            "if (emailFilled && !hasPwNow) {\n"
            "  await clickSubmit();\n"
            "  const pwDead = Date.now() + 5000;\n"
            "  while (Date.now() < pwDead && !hasPwNow) {\n"
            "    await new Promise((r) => setTimeout(r, 350));\n"
            "    try { hasPwNow = await page.evaluate(() => !!Array.from(document.querySelectorAll('input[type=\"password\"]')).find((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })); } catch (_) {}\n"
            "  }\n"
            "}\n"
            "const pwFilled = hasPwNow && loginSecret ? await fillVisible(['input[type=\"password\"]'], loginSecret, true) : false;\n"
            "let submitted = '';\n"
            "if (pwFilled || emailFilled) {\n"
            "  submitted = await clickSubmit();\n"
            "  if (!submitted) { try { await page.keyboard.press('Enter'); submitted = 'enter'; } catch (_) {} }\n"
            "}\n"
            "let out = { email_filled: emailFilled, password_filled: pwFilled, submitted: !!submitted, url: await page.url(), title: await page.title(), has_password: hasPwNow, has_captcha: false, has_2fa: false, invalid_credentials: false, text: '' };\n"
            f"const deadline = Date.now() + {tmo};\n"
            "if (pwFilled || submitted) {\n"
            "  while (Date.now() < deadline) {\n"
            "    await new Promise((r) => setTimeout(r, 550));\n"
            "    try {\n"
            "      out.url = await page.url();\n"
            "      out.title = await page.title();\n"
            "      const info = await page.evaluate(() => {\n"
            "        const text = String(document.body ? (document.body.innerText || '') : '').replace(/\\s+/g, ' ').slice(0, 3000).toLowerCase();\n"
            "        const hasPw = !!Array.from(document.querySelectorAll('input[type=\"password\"]')).find((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; });\n"
            "        return { text, hasPw };\n"
            "      });\n"
            "      out.text = info.text || '';\n"
            "      out.has_password = !!info.hasPw;\n"
            "      out.has_captcha = /(recaptcha|hcaptcha|verify you are human|bukan robot|ketik teks yang anda dengar|masukkan karakter)/i.test(out.text);\n"
            "      out.invalid_credentials = /(wrong password|kata sandi salah|sandi salah|incorrect password|invalid credentials|email atau password salah)/i.test(out.text);\n"
            "      out.has_2fa = /(2-step|2 langkah|kode verifikasi|verification code|enter code|ketuk ya di ponsel|tap yes on your phone|authenticator|passkey|kunci sandi)/i.test(out.text);\n"
            "      if (out.has_captcha || out.invalid_credentials || out.has_2fa) break;\n"
            "      if (!out.url.includes('accounts.google.com') && !out.has_password && !/(\\/login|\\/signin|\\/auth)/.test(out.url.toLowerCase())) break;\n"
            "    } catch (_) {}\n"
            "  }\n"
            "}\n"
            "console.log(" + json.dumps(_MARKER) + " + JSON.stringify(Object.assign({ status: 'success', space: task.name, page_label: page.label }, out)));\n"
        )
        kw: dict[str, Any] = {"timeout": max(30, tmo // 1000 + 20)}
        if password:
            kw["secret_value"] = password
        return await self._run_mjs(script, **kw)

    async def secure_login(
        self,
        *,
        nd_id: str = "",
        url: str = "",
        account: str = "",
        space: str = "",
        page_label: str = "p1",
    ) -> dict[str, Any]:
        """Log in using stored DPAPI per-node credentials (Gmail + hidden password) without exposing secrets."""
        return await self.google_login(
            url=url,
            account=account,
            space=space,
            page_label=page_label,
            nd_id=nd_id,
        )

    async def google_login(
        self,
        *,
        url: str = "",
        account: str = "",
        space: str = "",
        page_label: str = "p1",
        nd_id: str = "",
    ) -> dict[str, Any]:
        """Sign in with Google or saved per-node credentials; injects DPAPI hidden password via child env when saved.

        Never returns or logs plaintext passwords, and never bypasses CAPTCHA/OTP — stops and reports needs_user_login instead.
        """
        from src.utils.google_accounts import find_site_account, record_site_account

        out_dir = self._resolve_output_dir()
        resolved_account: dict[str, Any] | None = None
        account_query = str(account or "").strip()
        node_cred = self._resolve_node_credential(nd_id=nd_id, email=account_query)
        if not account_query and node_cred and node_cred.get("email"):
            account_query = str(node_cred["email"]).strip()
        if not account_query and str(url or "").strip():
            mapped = find_site_account(out_dir, url)
            if mapped and mapped.get("email"):
                account_query = str(mapped["email"])
                if not node_cred:
                    node_cred = self._resolve_node_credential(nd_id=nd_id, email=account_query)
        if account_query:
            resolved_account = self.resolve_registered_account(account_query)
            if resolved_account is None and node_cred and node_cred.get("email"):
                resolved_account = {
                    "label": node_cred["email"],
                    "email": node_cred["email"],
                    "ego_profile_id": "",
                    "source": "node_credential",
                }
            elif resolved_account is None and "@" in account_query:
                resolved_account = {
                    "label": account_query,
                    "email": account_query,
                    "ego_profile_id": "",
                    "source": "inline_email",
                }
            elif resolved_account is None:
                return {
                    "status": "error",
                    "message": (
                        f"Akun Google '{account_query}' belum terdaftar di XiaoDesk. "
                        "Daftarkan di Dashboard > Ego Lite > Akun Google Terdaftar, isi di Pengaturan Node, atau panggil ego.accounts."
                    ),
                }
        secret_password = str((node_cred or {}).get("password") or "")
        steps: list[dict[str, Any]] = []
        opened: dict[str, Any] = {}
        if str(url or "").strip():
            open_account = (
                str(resolved_account.get("label") or resolved_account.get("email") or "")
                if (resolved_account and resolved_account.get("ego_profile_id"))
                else ""
            )
            opened = await self.open_url(
                str(url).strip(),
                space=space or _DEFAULT_SPACE,
                account=open_account,
                page_label=page_label or "p1",
                bring_to_front=True,
            )
            if opened.get("status") == "error":
                return opened
            if opened.get("account") and not resolved_account:
                resolved_account = self.resolve_registered_account(str(opened["account"].get("email") or "")) or opened["account"]
            sp = str(opened.get("space") or space or _DEFAULT_SPACE)
            lbl = str(opened.get("page_label") or page_label or "p1")
            steps.append({"step": "open", "ok": True, "space": sp, "url": opened.get("url", ""), "title": opened.get("title", "")})
        else:
            st = await self.state(space=space, page_label=page_label)
            sp = str(st.get("space") or space or _DEFAULT_SPACE)
            lbl = str(st.get("page_label") or page_label or "p1")
            steps.append({"step": "state", "exists": bool(st.get("exists")), "space": sp, "url": st.get("url", "")})

        chk = await self.session_check(space=sp, page_label=lbl)
        steps.append({"step": "session_check_initial", "state": chk.get("state"), "url": chk.get("url", "")})
        if chk.get("logged_in"):
            return {
                "status": "success",
                "logged_in": True,
                "state": "logged_in",
                "already_logged_in": True,
                "password_hidden": True,
                "account": resolved_account,
                "space": sp,
                "page_label": lbl,
                "url": chk.get("url", ""),
                "title": chk.get("title", ""),
                "steps": steps,
                "message": "Sesi sudah aktif — tidak perlu login.",
            }
        if chk.get("state") == "captcha_blocked":
            return {
                "status": "success",
                "logged_in": False,
                "state": "captcha_blocked",
                "needs_user_login": True,
                "password_hidden": True,
                "account": resolved_account,
                "space": sp,
                "page_label": lbl,
                "url": chk.get("url", ""),
                "steps": steps,
                "message": "Terdeteksi CAPTCHA — selesaikan manual di jendela Ego Lite, lalu panggil ego.session_check.",
            }

        email = str((resolved_account or {}).get("email") or (node_cred or {}).get("email") or "").strip().lower()
        chk_url_low = str(chk.get("url") or "").lower()
        already_google = "accounts.google.com" in chk_url_low
        tmo = 12000

        async def _finish_secret_step(current_url: str) -> dict[str, Any] | None:
            pw_res = await self._fill_secret_password_and_submit(
                space=sp,
                page_label=lbl,
                email=email,
                password=secret_password,
            )
            if pw_res.get("status") != "success":
                return pw_res
            steps.append({
                "step": "secure_password_fill",
                "email_filled": bool(pw_res.get("email_filled")),
                "password_filled": bool(pw_res.get("password_filled")),
                "password_hidden": True,
                "submitted": bool(pw_res.get("submitted")),
                "url": pw_res.get("url", ""),
            })
            if pw_res.get("has_captcha"):
                return {
                    "status": "success",
                    "logged_in": False,
                    "state": "captcha_blocked",
                    "needs_user_login": True,
                    "password_hidden": True,
                    "account": resolved_account,
                    "space": sp,
                    "page_label": lbl,
                    "url": pw_res.get("url") or current_url,
                    "steps": steps,
                    "message": "CAPTCHA muncul setelah pengisian kredensial. Selesaikan manual di jendela Ego Lite lalu panggil ego.session_check.",
                }
            if pw_res.get("invalid_credentials"):
                return {
                    "status": "success",
                    "logged_in": False,
                    "state": "invalid_credentials",
                    "needs_user_login": True,
                    "password_hidden": True,
                    "account": resolved_account,
                    "space": sp,
                    "page_label": lbl,
                    "url": pw_res.get("url") or current_url,
                    "steps": steps,
                    "message": "Email atau password node ditolak oleh situs. Perbarui password di Pengaturan Node Automation lalu ulangi.",
                }
            if pw_res.get("has_2fa"):
                return {
                    "status": "success",
                    "logged_in": False,
                    "state": "needs_user_login",
                    "needs_user_login": True,
                    "password_hidden": True,
                    "account": resolved_account,
                    "space": sp,
                    "page_label": lbl,
                    "url": pw_res.get("url") or current_url,
                    "steps": steps,
                    "message": "Membutuhkan OTP / Verifikasi 2 Langkah dari pengguna di jendela Ego Lite, lalu panggil ego.session_check.",
                }
            return None

        stage = "google_accounts" if already_google else "not_found"
        r1: dict[str, Any] = {"url": chk.get("url", ""), "title": chk.get("title", ""), "emails": [], "has_password": bool(chk.get("has_password_input"))}
        if already_google and chk.get("has_password_input"):
            if secret_password:
                early = await _finish_secret_step(str(chk.get("url") or ""))
                if early is not None:
                    return early
                stage = "returned"
            else:
                return {
                    "status": "success",
                    "logged_in": False,
                    "state": "needs_user_login",
                    "needs_user_login": True,
                    "password_hidden": True,
                    "account": resolved_account,
                    "space": sp,
                    "page_label": lbl,
                    "url": chk.get("url", ""),
                    "steps": steps,
                    "message": "Google meminta password/verifikasi tambahan. Simpan password aman di Pengaturan Node atau selesaikan manual di jendela Ego Lite.",
                }
        elif not already_google:
            # Find & click the Google login button, then wait for accounts.google.com or return
            script = (
                f"{_ENSURE_SPACE_JS}\n"
                f"const task = await _ensureSpace({json.dumps(sp)});\n"
                f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
                "const clicked = await page.evaluate(() => {\n"
                "  const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim().toLowerCase();\n"
                "  const els = Array.from(document.querySelectorAll('button,a,[role=\"button\"],[role=\"link\"],input[type=\"submit\"]'));\n"
                "  let best = null;\n"
                "  let fallbackLogin = null;\n"
                "  const isGoogleHost = /(^|\\.)google\\.com$/i.test(location.hostname || '');\n"
                "  for (const el of els) {\n"
                "    const r = el.getBoundingClientRect();\n"
                "    if (r.width <= 0 || r.height <= 0) continue;\n"
                "    const t = clean(el.innerText || el.value || el.getAttribute('aria-label') || el.title || el.textContent);\n"
                "    if (isGoogleHost && !fallbackLogin && (t === 'login' || t === 'log in' || t === 'sign in' || t === 'masuk')) {\n"
                "      fallbackLogin = el;\n"
                "    }\n"
                "    if (!t.includes('google')) continue;\n"
                "    if (!(t.includes('masuk') || t.includes('login') || t.includes('sign in') || t.includes('continue') || t.includes('lanjut') || t.includes('daftar') || t.includes('sign up'))) continue;\n"
                "    try { el.scrollIntoView({ block: 'center' }); } catch (_) {}\n"
                "    el.click();\n"
                "    best = { text: t.slice(0, 80), tag: el.tagName.toLowerCase() };\n"
                "    break;\n"
                "  }\n"
                "  if (!best && fallbackLogin) {\n"
                "    const ft = clean(fallbackLogin.innerText || fallbackLogin.getAttribute('aria-label') || fallbackLogin.textContent);\n"
                "    try { fallbackLogin.scrollIntoView({ block: 'center' }); } catch (_) {}\n"
                "    fallbackLogin.click();\n"
                "    best = { text: ft.slice(0, 80), tag: fallbackLogin.tagName.toLowerCase() };\n"
                "  }\n"
                "  return best;\n"
                "});\n"
                "let stage = 'not_found'; let out = { clicked, url: await page.url(), title: await page.title(), has_password: false, text: '', emails: [] };\n"
                f"const deadline = Date.now() + {tmo};\n"
                "if (clicked) {\n"
                "  while (Date.now() < deadline) {\n"
                "    out.url = await page.url();\n"
                "    out.title = await page.title();\n"
                "    try {\n"
                "      const info = await page.evaluate(() => {\n"
                "        const text = String(document.body ? (document.body.innerText || '') : '').replace(/\\s+/g, ' ').slice(0, 4000);\n"
                "        const hasPw = !!document.querySelector('input[type=\"password\"]');\n"
                "        const emails = Array.from(new Set((text.match(/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\\.[a-zA-Z]{2,}/g) || []).map((s) => s.toLowerCase())));\n"
                "        return { text, has_password: hasPw, emails };\n"
                "      });\n"
                "      out.text = String(info.text || '').toLowerCase(); out.has_password = !!info.has_password; out.emails = info.emails || [];\n"
                "    } catch (_) {}\n"
                "    if (out.url.includes('accounts.google.com')) { stage = 'google_accounts'; break; }\n"
                "    if (!out.url.includes('accounts.google.com') && clicked && out.url.length > 0 && (out.text.length > 0)) { stage = 'returned'; break; }\n"
                "    await new Promise((r) => setTimeout(r, 500));\n"
                "  }\n"
                "}\n"
                "console.log(" + json.dumps(_MARKER) + " + JSON.stringify(Object.assign({ status: 'success', stage, space: task.name, page_label: page.label }, out)));\n"
            )
            r1 = await self._run_mjs(script, timeout=max(30, tmo // 1000 + 20))
            if r1.get("status") != "success":
                return r1
            steps.append({"step": "click_google", "clicked": bool(r1.get("clicked")), "stage": r1.get("stage"), "url": r1.get("url", "")})
            stage = str(r1.get("stage") or "not_found")
            if stage == "not_found" or not r1.get("clicked"):
                if secret_password and (chk.get("has_password_input") or email):
                    early = await _finish_secret_step(str(r1.get("url") or chk.get("url") or ""))
                    if early is not None:
                        return early
                    stage = "returned"
                else:
                    return {
                        "status": "success",
                        "logged_in": False,
                        "state": "google_button_not_found",
                        "needs_user_login": True,
                        "password_hidden": True,
                        "account": resolved_account,
                        "space": sp,
                        "page_label": lbl,
                        "url": r1.get("url", ""),
                        "title": r1.get("title", ""),
                        "steps": steps,
                        "message": "Tombol 'Masuk dengan Google' tidak ditemukan. Cek isi halaman lewat ego.read_text / ego.extract(what='links'), atau user bisa login manual di jendela Ego Lite.",
                    }
            elif r1.get("has_password"):
                if secret_password:
                    early = await _finish_secret_step(str(r1.get("url") or ""))
                    if early is not None:
                        return early
                    stage = "returned"
                else:
                    return {
                        "status": "success",
                        "logged_in": False,
                        "state": "needs_user_login",
                        "needs_user_login": True,
                        "password_hidden": True,
                        "account": resolved_account,
                        "space": sp,
                        "page_label": lbl,
                        "url": r1.get("url", ""),
                        "steps": steps,
                        "message": "Google meminta password/verifikasi tambahan. XiaoDesk tidak mengisi password/OTP — minta user menyelesaikannya di jendela Ego Lite (atau isi password tersembunyi di Pengaturan Node), lalu panggil ego.session_check.",
                    }
        if stage == "google_accounts":
            if not email:
                candidates = r1.get("emails") or []
                return {
                    "status": "success",
                    "logged_in": False,
                    "state": "needs_user_login",
                    "needs_user_login": True,
                    "password_hidden": True,
                    "available_emails": candidates[:8],
                    "account": None,
                    "space": sp,
                    "page_label": lbl,
                    "url": r1.get("url", ""),
                    "steps": steps,
                    "message": "Halaman pemilih akun Google terbuka tetapi tidak ada akun terdaftar. Isi email/password di Pengaturan Node atau daftarkan akun di ego.accounts.",
                }
            script2 = (
                f"{_ENSURE_SPACE_JS}\n"
                f"const task = await _ensureSpace({json.dumps(sp)});\n"
                f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
                f"const targetEmail = {json.dumps(email)};\n"
                "let clickedAccount = false;\n"
                "try {\n"
                "  clickedAccount = await page.evaluate((em) => {\n"
                "    const els = Array.from(document.querySelectorAll('[data-identifier], li, div[role=\"link\"], a, button'));\n"
                "    for (const el of els) {\n"
                "      const r = el.getBoundingClientRect();\n"
                "      if (r.width <= 0 || r.height <= 0) continue;\n"
                "      const t = String(el.innerText || el.textContent || el.getAttribute('data-identifier') || '').toLowerCase();\n"
                "      if (t.includes(em)) { try { el.scrollIntoView({ block: 'center' }); } catch (_) {} el.click(); return true; }\n"
                "    }\n"
                "    const useAnother = els.find((el) => /use another account|gunakan akun lain/i.test(String(el.innerText || el.textContent || '')));\n"
                "    if (useAnother) { useAnother.click(); return 'use_another'; }\n"
                "    return false;\n"
                "  }, targetEmail);\n"
                "} catch (_) {}\n"
                "if (clickedAccount === 'use_another') {\n"
                "  await new Promise((r) => setTimeout(r, 600));\n"
                "  try {\n"
                "    const filledEmail = await page.evaluate((em) => {\n"
                "      const inp = document.querySelector('#identifierId, input[type=\"email\"]');\n"
                "      if (!inp) return false;\n"
                "      inp.focus();\n"
                "      const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');\n"
                "      if (desc && desc.set) desc.set.call(inp, em); else inp.value = em;\n"
                "      inp.dispatchEvent(new Event('input', { bubbles: true }));\n"
                "      inp.dispatchEvent(new Event('change', { bubbles: true }));\n"
                "      const nxt = document.querySelector('#identifierNext button, #identifierNext, button[type=\"submit\"]');\n"
                "      if (nxt) nxt.click();\n"
                "      return true;\n"
                "    }, targetEmail);\n"
                "    clickedAccount = !!filledEmail;\n"
                "  } catch (_) { clickedAccount = false; }\n"
                "}\n"
                "let out = { clicked_account: !!clickedAccount, url: await page.url(), title: await page.title(), has_password: false, text: '', emails: [] };\n"
                f"const deadline = Date.now() + {tmo};\n"
                "if (clickedAccount) {\n"
                "  while (Date.now() < deadline) {\n"
                "    out.url = await page.url();\n"
                "    out.title = await page.title();\n"
                "    try {\n"
                "      const info = await page.evaluate(() => ({\n"
                "        text: String(document.body ? (document.body.innerText || '') : '').replace(/\\s+/g, ' ').slice(0, 3000).toLowerCase(),\n"
                "        has_password: !!document.querySelector('input[type=\"password\"]'),\n"
                "      }));\n"
                "      out.text = info.text || ''; out.has_password = !!info.has_password;\n"
                "    } catch (_) {}\n"
                "    if (!out.url.includes('accounts.google.com')) break;\n"
                "    if (out.has_password) break;\n"
                "    await new Promise((r) => setTimeout(r, 500));\n"
                "  }\n"
                "}\n"
                "console.log(" + json.dumps(_MARKER) + " + JSON.stringify(Object.assign({ status: 'success', space: task.name, page_label: page.label }, out)));\n"
            )
            r2 = await self._run_mjs(script2, timeout=max(30, tmo // 1000 + 20))
            steps.append({"step": "click_account", "clicked": bool(r2.get("clicked_account")), "url": r2.get("url", "")})
            if r2.get("status") != "success":
                return r2
            if not r2.get("clicked_account"):
                if secret_password:
                    early = await _finish_secret_step(str(r2.get("url") or r1.get("url") or ""))
                    if early is not None:
                        return early
                else:
                    return {
                        "status": "success",
                        "logged_in": False,
                        "state": "needs_user_login",
                        "needs_user_login": True,
                        "password_hidden": True,
                        "available_emails": r1.get("emails") or [],
                        "account": resolved_account,
                        "space": sp,
                        "page_label": lbl,
                        "url": r2.get("url") or r1.get("url", ""),
                        "steps": steps,
                        "message": f"Akun {email} tidak ditemukan di halaman pemilih Google. Minta user memilih akun manual lalu panggil ego.session_check.",
                    }
            if r2.get("has_password"):
                if secret_password:
                    early = await _finish_secret_step(str(r2.get("url") or ""))
                    if early is not None:
                        return early
                else:
                    return {
                        "status": "success",
                        "logged_in": False,
                        "state": "needs_user_login",
                        "needs_user_login": True,
                        "password_hidden": True,
                        "account": resolved_account,
                        "space": sp,
                        "page_label": lbl,
                        "url": r2.get("url", ""),
                        "steps": steps,
                        "message": "Google meminta password/2FA/verifikasi. Simpan password aman di Pengaturan Node atau selesaikan manual di jendela Ego Lite lalu panggil ego.session_check.",
                    }
            elif any(k in str(r2.get("text") or "") for k in ("verifikasi", "2-step", "2 langkah", "kode verifikasi", "phone", "nomor telepon")):
                return {
                    "status": "success",
                    "logged_in": False,
                    "state": "needs_user_login",
                    "needs_user_login": True,
                    "password_hidden": True,
                    "account": resolved_account,
                    "space": sp,
                    "page_label": lbl,
                    "url": r2.get("url", ""),
                    "steps": steps,
                    "message": "Google meminta verifikasi 2 langkah / nomor telepon. Selesaikan manual di jendela Ego Lite lalu panggil ego.session_check.",
                }
        final = await self.session_check(space=sp, page_label=lbl)
        steps.append({"step": "session_check_final", "state": final.get("state"), "url": final.get("url", "")})
        logged = bool(final.get("logged_in"))
        if logged and resolved_account and email and str(final.get("url") or "").startswith(("http://", "https://")):
            try:
                record_site_account(out_dir, str(final.get("url") or url or ""), email, source="google_login")
            except Exception:
                pass
        used_pw = any(s.get("step") == "secure_password_fill" and s.get("password_filled") for s in steps)
        out = {
            "status": "success",
            "logged_in": logged,
            "state": final.get("state") or ("logged_in" if logged else "needs_user_login"),
            "needs_user_login": not logged,
            "used_saved_password": used_pw,
            "password_hidden": True,
            "account": resolved_account,
            "space": sp,
            "page_label": lbl,
            "url": final.get("url", ""),
            "title": final.get("title", ""),
            "steps": steps,
            "message": (
                f"Berhasil login aman dengan akun {email or 'terpilih'}"
                + (" (password DPAPI tersembunyi terpakai)." if used_pw else ".")
                if logged
                else "Masih belum login setelah proses login — minta user menyelesaikan verifikasi manual lalu panggil ego.session_check."
            ),
        }
        self._record_active_space(out, action="google_login")
        return out

    async def dismiss_notifications(
        self,
        *,
        space: str = _DEFAULT_SPACE,
        page_label: str = "p1",
        close_popup_tabs: bool = False,
        suppress_permissions: bool = True,
        native_ui: bool = True,
    ) -> dict[str, Any]:
        """Dismiss annoying browser JS dialogs, native permission/save-password bubbles, DOM popups/cookie banners, and extra popup tabs.

        Never touches CAPTCHA / human-verification widgets or primary Login walls.
        """
        sp = (space or _DEFAULT_SPACE).strip() or _DEFAULT_SPACE
        lbl = (page_label or "p1").strip() or "p1"
        script = (
            f"{_ENSURE_SPACE_JS}\n"
            f"const task = await _ensureSpace({json.dumps(sp)});\n"
            f"const page = await _pickPage(task, {json.dumps(lbl)});\n"
            f"const doClosePopupTabs = {json.dumps(bool(close_popup_tabs))};\n"
            f"const doSuppressPerms = {json.dumps(bool(suppress_permissions))};\n"
            "const actions = [];\n"
            "// 1. Dismiss any blocking JS alert/confirm/prompt dialog first\n"
            "try { const d = await page.dismissDialog(); if (d !== false) actions.push({ layer: 'js_dialog', action: 'dismiss' }); } catch (_) {}\n"
            "const curUrl = await page.url().catch(() => '');\n"
            "// 2. Suppress Chromium browser permission prompts (notifications/geolocation) via CDP\n"
            "if (doSuppressPerms && curUrl.startsWith('http')) {\n"
            "  try {\n"
            "    const origin = new URL(curUrl).origin;\n"
            "    for (const permName of ['notifications', 'geolocation']) {\n"
            "      try {\n"
            "        await task.cdp('Browser.setPermission', { origin, permission: { name: permName }, setting: 'denied' });\n"
            "        actions.push({ layer: 'cdp_permission', permission: permName, setting: 'denied', origin });\n"
            "      } catch (_) {}\n"
            "    }\n"
            "  } catch (_) {}\n"
            "}\n"
            "// 3. Dismiss in-page popups, modals, app banners, cookie banners, and pointer-blocking backdrops (preserving login & CAPTCHA)\n"
            "let domRes = { clicked: [], hidden: [], unlocked_scroll: false, skipped_security: false, modal_still_open: false };\n"
            "try {\n"
            "  domRes = await page.evaluate(() => {\n"
            "    const clicked = [];\n"
            "    const hidden = [];\n"
            "    let skipped_security = false;\n"
            "    const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim().toLowerCase();\n"
            "    const isSecurityGate = (el) => {\n"
            "      if (!el) return false;\n"
            "      if (el.querySelector('input[type=\"password\"], iframe[src*=\"recaptcha\"], iframe[src*=\"hcaptcha\"], iframe[src*=\"turnstile\"], .g-recaptcha, .h-captcha')) return true;\n"
            "      const t = clean(el.innerText || el.textContent || '').slice(0, 1200);\n"
            "      return /(recaptcha|hcaptcha|verify you are human|bukan robot|masuk dengan google|sign in with google|masukkan kata sandi|enter your password)/.test(t);\n"
            "    };\n"
            "    const closeBtnRx = /^(tutup|close|nanti|nanti saja|later|maybe later|skip|lewati|tolak|reject|decline|no thanks|tidak, terima kasih|tidak|dismiss|mengerti|got it|ok|oke|×|✕|✖|x|󰅖)$/i;\n"
            "    const closeAttrRx = /(close|tutup|dismiss|decline|reject|cancel|cookie|consent|skip)/i;\n"
            "    const containerSels = '[role=\"dialog\"],[aria-modal=\"true\"],.modal,.popup,.popover,.toast,.snackbar,[class*=\"cookie\" i],[id*=\"cookie\" i],[class*=\"consent\" i],[id*=\"consent\" i],[class*=\"banner\" i],[class*=\"popup\" i],[class*=\"overlay\" i],[class*=\"backdrop\" i],div[style*=\"position: fixed\"],div[style*=\"position:fixed\"],article';\n"
            "    const containers = Array.from(document.querySelectorAll(containerSels));\n"
            "    const vw = window.innerWidth || 1280;\n"
            "    const vh = window.innerHeight || 720;\n"
            "    for (const c of containers) {\n"
            "      const cr = c.getBoundingClientRect();\n"
            "      if (cr.width <= 0 || cr.height <= 0) continue;\n"
            "      const cs = getComputedStyle(c);\n"
            "      if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;\n"
            "      if (c.tagName === 'ARTICLE') {\n"
            "        const txt = clean(c.innerText || '');\n"
            "        if (!(txt.includes('unduh') || txt.includes('download') || txt.includes('cookie') || txt.includes('notifikasi'))) continue;\n"
            "      }\n"
            "      if (isSecurityGate(c)) { skipped_security = true; continue; }\n"
            "      const btns = Array.from(c.querySelectorAll('button,a,[role=\"button\"],[role=\"link\"],span[aria-label],div[aria-label]'));\n"
            "      let closedThis = false;\n"
            "      for (const b of btns) {\n"
            "        const br = b.getBoundingClientRect();\n"
            "        if (br.width <= 0 || br.height <= 0) continue;\n"
            "        const txt = clean(b.innerText || b.textContent || '');\n"
            "        const aria = clean(b.getAttribute('aria-label') || b.getAttribute('title') || '');\n"
            "        const cls = clean(b.className || '');\n"
            "        if (closeBtnRx.test(txt) || closeBtnRx.test(aria) || (txt.length <= 2 && closeAttrRx.test(aria + ' ' + cls))) {\n"
            "          try { b.click(); clicked.push((txt || aria || cls || b.tagName).slice(0, 60)); closedThis = true; break; } catch (_) {}\n"
            "        }\n"
            "      }\n"
            "      if (clicked.length >= 8) break;\n"
            "      if (!closedThis && (cs.position === 'fixed' || cs.position === 'sticky')) {\n"
            "        const zi = parseInt(cs.zIndex || '0', 10) || 0;\n"
            "        const isBackdrop = zi >= 500 && cr.width >= vw * 0.55 && cr.height >= vh * 0.55 && !c.querySelector('main, nav, table, article');\n"
            "        const isBanner = zi >= 50 && cr.height <= 140 && cr.width >= vw * 0.6 && (/(cookie|notifikasi|notification|unduh|download|promo|subscribe|langganan)/i.test(clean(c.innerText || '')));\n"
            "        if (isBackdrop || isBanner) {\n"
            "          c.style.setProperty('display', 'none', 'important');\n"
            "          c.style.setProperty('pointer-events', 'none', 'important');\n"
            "          hidden.push((clean(c.className || c.id || c.tagName)).slice(0, 60));\n"
            "        }\n"
            "      }\n"
            "    }\n"
            "    let unlocked_scroll = false;\n"
            "    for (const rootEl of [document.documentElement, document.body]) {\n"
            "      if (rootEl && getComputedStyle(rootEl).overflow === 'hidden') {\n"
            "        rootEl.style.overflow = 'auto';\n"
            "        unlocked_scroll = true;\n"
            "      }\n"
            "    }\n"
            "    const modal_still_open = Array.from(document.querySelectorAll('[role=\"dialog\"],[aria-modal=\"true\"]')).some((m) => {\n"
            "      const r = m.getBoundingClientRect();\n"
            "      return r.width > 0 && r.height > 0 && !isSecurityGate(m);\n"
            "    });\n"
            "    return { clicked, hidden, unlocked_scroll, skipped_security, modal_still_open };\n"
            "  });\n"
            "} catch (_) {}\n"
            "for (const lblClick of (domRes.clicked || [])) actions.push({ layer: 'dom_close_click', label: lblClick });\n"
            "for (const hLbl of (domRes.hidden || [])) actions.push({ layer: 'dom_overlay_hide', label: hLbl });\n"
            "if (domRes.unlocked_scroll) actions.push({ layer: 'dom_scroll_unlock' });\n"
            "if (domRes.modal_still_open) {\n"
            "  try { await page.keyboard.press('Escape'); actions.push({ layer: 'page_escape' }); } catch (_) {}\n"
            "}\n"
            "// 4. Optionally close extra popup/blank tabs opened by sites/ads (never closing target tab or user tabs)\n"
            "if (doClosePopupTabs) {\n"
            "  try {\n"
            "    const pages = await task.pages();\n"
            "    for (const p of pages) {\n"
            "      if (p.label === page.label || p.openedBy === 'unknown') continue;\n"
            "      const pu = await p.url().catch(() => '');\n"
            "      if (!pu || pu === 'about:blank' || doClosePopupTabs) {\n"
            "        await p.close().catch(() => {});\n"
            "        actions.push({ layer: 'popup_tab_close', page_label: p.label, url: pu });\n"
            "      }\n"
            "    }\n"
            "  } catch (_) {}\n"
            "}\n"
            "const snap = await page.snapshot().catch(() => '');\n"
            "console.log(" + json.dumps(_MARKER) + " + JSON.stringify({ status: 'success', space: task.name, page_label: page.label, url: curUrl, title: await page.title().catch(() => ''), actions, skipped_security: !!domRes.skipped_security, snapshot: snap }));\n"
        )
        res = await self._run_mjs(script, timeout=30)
        if res.get("status") != "success":
            return res
        actions = list(res.get("actions") or [])
        if native_ui and not self._binary_override:
            nat = await asyncio.to_thread(_dismiss_native_browser_bubbles_win32)
            for d in nat.get("dismissed") or []:
                actions.append(d)
            if nat.get("warning"):
                res["native_warning"] = nat["warning"]
        res["actions"] = actions
        res["dismissed_count"] = len(actions)
        res["message"] = (
            f"Berhasil membersihkan {len(actions)} notifikasi/popup pengganggu."
            if actions
            else "Tidak ada notifikasi/popup aktif yang perlu ditutup (izin notifikasi browser tetap ditekan)."
        )
        self._record_active_space(res, action="dismiss_notifications")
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
