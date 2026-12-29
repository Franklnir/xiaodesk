"""Local Google account registry + learned site→account mapping shared between XiaoDesk Desktop UI and ego.* MCP tools.

Stored as JSON inside Documents/XiaoDesk/Data/ so both the Desktop app process and the
MCP server process read the same files. Only metadata (label, email, Ego Lite profile id)
is stored — never passwords or cookies.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_REGISTRY_FILENAME = "google_accounts.json"
_SITE_ACCOUNTS_FILENAME = "site_accounts.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def normalize_email(email: str) -> str:
    return str(email or "").strip().lower()


def _validate_email(email: str) -> str:
    clean = normalize_email(email)
    if not clean or "@" not in clean or clean.startswith("@") or clean.endswith("@") or " " in clean:
        raise ValueError("Email Google tidak valid.")
    return clean


def slug_for_email(email: str) -> str:
    local = normalize_email(email).split("@", 1)[0]
    slug = re.sub(r"[^a-z0-9]+", "-", local).strip("-")
    return slug[:32] or "akun"


def account_space_name(email: str) -> str:
    """Dedicated Ego Lite TaskSpace per registered account (profile locked at creation)."""
    return f"xiaodesk-acc-{slug_for_email(email)}"


def _data_dir_of(output_dir: str | Path | None = None) -> Path:
    if output_dir is not None:
        out = Path(output_dir)
    else:
        from src.utils.user_hub import resolve_output_dir

        out = resolve_output_dir()
    data_dir = out.parent / "Data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def accounts_file(output_dir: str | Path | None = None) -> Path:
    return _data_dir_of(output_dir) / _REGISTRY_FILENAME


def site_accounts_file(output_dir: str | Path | None = None) -> Path:
    return _data_dir_of(output_dir) / _SITE_ACCOUNTS_FILENAME


def load_accounts(output_dir: str | Path | None = None) -> list[dict[str, Any]]:
    path = accounts_file(output_dir)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    items = raw.get("accounts") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    clean: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        email = normalize_email(item.get("email") or "")
        if not email or "@" not in email:
            continue
        clean.append(
            {
                "acc_id": str(item.get("acc_id") or "") or f"acc_{uuid.uuid4().hex[:8]}",
                "label": str(item.get("label") or "").strip(),
                "email": email,
                "ego_profile_id": str(item.get("ego_profile_id") or "").strip(),
                "ego_profile_name": str(item.get("ego_profile_name") or "").strip(),
                "is_default": bool(item.get("is_default")),
                "created_at": str(item.get("created_at") or _now_iso()),
                "updated_at": str(item.get("updated_at") or _now_iso()),
            }
        )
    clean.sort(key=lambda a: (not a.get("is_default"), (a.get("label") or a.get("email")).lower()))
    return clean


def save_accounts(output_dir: str | Path | None, accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    path = accounts_file(output_dir)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"accounts": accounts}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return accounts


def upsert_account(
    output_dir: str | Path | None,
    *,
    label: str = "",
    email: str = "",
    ego_profile_id: str = "",
    ego_profile_name: str = "",
    is_default: bool | None = None,
    acc_id: str = "",
) -> dict[str, Any]:
    email_clean = _validate_email(email)
    accounts = load_accounts(output_dir)
    now = _now_iso()
    target: dict[str, Any] | None = None
    for acc in accounts:
        if acc_id and acc["acc_id"] == acc_id:
            target = acc
            break
        if acc["email"] == email_clean:
            target = acc
            break
    if target is None:
        target = {
            "acc_id": acc_id or f"acc_{uuid.uuid4().hex[:8]}",
            "label": label.strip() or email_clean.split("@", 1)[0],
            "email": email_clean,
            "ego_profile_id": ego_profile_id.strip(),
            "ego_profile_name": ego_profile_name.strip(),
            "is_default": False,
            "created_at": now,
            "updated_at": now,
        }
        accounts.append(target)
    else:
        if label.strip():
            target["label"] = label.strip()
        if target.get("email") != email_clean:
            duplicate = next((a for a in accounts if a is not target and a["email"] == email_clean), None)
            if duplicate:
                raise ValueError(f"Akun dengan email {email_clean} sudah terdaftar.")
            target["email"] = email_clean
        if ego_profile_id.strip():
            target["ego_profile_id"] = ego_profile_id.strip()
        if ego_profile_name.strip():
            target["ego_profile_name"] = ego_profile_name.strip()
        target["updated_at"] = now

    if is_default is True:
        for acc in accounts:
            acc["is_default"] = acc is target
    elif is_default is False:
        target["is_default"] = False
    elif not any(acc.get("is_default") for acc in accounts):
        target["is_default"] = True

    save_accounts(output_dir, accounts)
    return target


def delete_account(output_dir: str | Path | None, acc_id: str) -> bool:
    target_id = str(acc_id or "").strip()
    if not target_id:
        return False
    accounts = load_accounts(output_dir)
    removed = next((a for a in accounts if a["acc_id"] == target_id), None)
    if removed is None:
        return False
    remaining = [a for a in accounts if a["acc_id"] != target_id]
    if remaining and not any(a.get("is_default") for a in remaining):
        remaining[0]["is_default"] = True
    save_accounts(output_dir, remaining)
    # Clean learned domain mappings pointing to the deleted account email
    if removed.get("email"):
        sites = load_site_accounts(output_dir)
        kept = {d: e for d, e in sites.items() if normalize_email(e.get("email") or "") != removed["email"]}
        if len(kept) != len(sites):
            _save_site_accounts(output_dir, kept)
    return True


def find_account(output_dir: str | Path | None, query: str) -> dict[str, Any] | None:
    q = normalize_email(query)
    if not q:
        return None
    accounts = load_accounts(output_dir)
    if not accounts:
        return None
    for acc in accounts:
        if acc["email"] == q or (acc.get("label") or "").strip().lower() == q:
            return dict(acc)
    for acc in accounts:
        if q in acc["email"] or q in (acc.get("label") or "").lower() or q in (acc.get("ego_profile_id") or "").lower():
            return dict(acc)
    return None


# ---------- learned domain -> account mapping ----------

def domain_of(target: str) -> str:
    raw = str(target or "").strip().lower()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        host = (urlparse(raw).hostname or "").lower()
    except Exception:
        return ""
    host = host[4:] if host.startswith("www.") else host
    return host


def load_site_accounts(output_dir: str | Path | None = None) -> dict[str, dict[str, Any]]:
    path = site_accounts_file(output_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    sites = raw.get("sites") if isinstance(raw, dict) else {}
    if not isinstance(sites, dict):
        return {}
    clean: dict[str, dict[str, Any]] = {}
    for dom, entry in sites.items():
        if not isinstance(entry, dict):
            continue
        d = domain_of(str(dom))
        email = normalize_email(entry.get("email") or "")
        if not d or not email:
            continue
        clean[d] = {
            "domain": d,
            "email": email,
            "acc_id": str(entry.get("acc_id") or ""),
            "label": str(entry.get("label") or ""),
            "source": str(entry.get("source") or "learned"),
            "updated_at": str(entry.get("updated_at") or _now_iso()),
        }
    return clean


def _save_site_accounts(output_dir: str | Path | None, sites: dict[str, dict[str, Any]]) -> None:
    path = site_accounts_file(output_dir)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"sites": sites}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def record_site_account(
    output_dir: str | Path | None,
    target: str,
    email: str,
    *,
    source: str = "learned",
    label: str = "",
) -> dict[str, Any] | None:
    """Remember which Google account works for a domain (auto-learned after successful account opens)."""
    dom = domain_of(target or "")
    email_clean = normalize_email(email or "")
    if not dom or not email_clean:
        return None
    sites = load_site_accounts(output_dir)
    existing = sites.get(dom) or {}
    acc = find_account(output_dir, email_clean)
    want_label = str(label or (acc or {}).get("label") or existing.get("label") or email_clean.split("@", 1)[0])
    if existing.get("email") == email_clean and existing.get("label") == want_label:
        return existing
    entry = {
        "domain": dom,
        "email": email_clean,
        "acc_id": str((acc or {}).get("acc_id") or existing.get("acc_id") or ""),
        "label": want_label,
        "source": source,
        "updated_at": _now_iso(),
    }
    sites[dom] = entry
    _save_site_accounts(output_dir, sites)
    return entry


def find_site_account(output_dir: str | Path | None, target: str) -> dict[str, Any] | None:
    dom = domain_of(target or "")
    if not dom:
        return None
    sites = load_site_accounts(output_dir)
    if dom in sites:
        return dict(sites[dom])
    matches = [d for d in sites if dom.endswith("." + d) or d.endswith("." + dom)]
    if matches:
        return dict(sites[max(matches, key=len)])
    return None


def sync_profiles_into_registry(
    output_dir: str | Path | None,
    profiles: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Refresh ego_profile_id/name for registered accounts using live Ego Lite profiles (matched by email)."""
    email_map: dict[str, dict[str, Any]] = {}
    for prof in profiles or []:
        if not isinstance(prof, dict):
            continue
        em = normalize_email(prof.get("email") or "")
        if em and em not in email_map:
            email_map[em] = prof
    accounts = load_accounts(output_dir)
    changed = False
    now = _now_iso()
    for acc in accounts:
        prof = email_map.get(acc["email"])
        if not prof:
            continue
        pid = str(prof.get("id") or prof.get("profile_id") or "").strip()
        pname = str(prof.get("name") or "").strip()
        acc_changed = False
        if pid and pid != acc.get("ego_profile_id"):
            acc["ego_profile_id"] = pid
            acc_changed = True
        if pname and pname != acc.get("ego_profile_name"):
            acc["ego_profile_name"] = pname
            acc_changed = True
        if acc_changed:
            acc["updated_at"] = now
            changed = True
    if changed:
        save_accounts(output_dir, accounts)
    return accounts


def import_profiles_to_registry(
    output_dir: str | Path | None,
    profiles: list[dict[str, Any]] | None,
) -> int:
    """Register every email-bearing Ego Lite profile that is not in the registry yet."""
    existing = {a["email"] for a in load_accounts(output_dir)}
    created = 0
    for prof in profiles or []:
        if not isinstance(prof, dict):
            continue
        em = normalize_email(prof.get("email") or "")
        if not em or em in existing:
            continue
        try:
            upsert_account(
                output_dir,
                label=em.split("@", 1)[0],
                email=em,
                ego_profile_id=str(prof.get("id") or prof.get("profile_id") or ""),
                ego_profile_name=str(prof.get("name") or ""),
            )
            existing.add(em)
            created += 1
        except Exception:
            continue
    return created
