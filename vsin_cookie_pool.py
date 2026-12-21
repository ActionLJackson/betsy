#!/usr/bin/env python3
"""
vsin_cookie_pool.py
===================
Rotates between distinct saved VSiN cookie jars (e.g., `vsin_cookies.pkl` and
`vsin_cookies_alt.pkl`, plus legacy `julian_cookies.pkl` / `pickalerts_cookies.pkl`)
so HTTP monitors can alternate accounts cleanly without ever logging raw cookie values.
"""

from __future__ import annotations

import hashlib
import json
import pickle
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

CANDIDATE_COOKIE_JARS: tuple[tuple[str, str, str], ...] = (
    ("primary", "vsin_cookies.pkl", "vsin_cookies.json"),
    ("alt", "vsin_cookies_alt.pkl", "vsin_cookies_alt.json"),
    ("julian", "julian_cookies.pkl", "julian_cookies.json"),
    ("pickalerts", "pickalerts_cookies.pkl", "pickalerts_cookies.json"),
)

ROTATION_STATE_FILENAME = "vsin_cookie_rotation.json"


def _filter_valid_cookies(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [
        c
        for c in raw
        if isinstance(c, dict) and c.get("name") and c.get("value") is not None and c.get("value") != ""
    ]


def _load_cookie_file_pair(repo_dir: Path, pkl_name: str, json_name: str) -> list[dict[str, Any]]:
    pkl_path = repo_dir / pkl_name
    if pkl_path.is_file():
        try:
            cookies = _filter_valid_cookies(pickle.loads(pkl_path.read_bytes()))
            if cookies:
                return cookies
        except Exception:
            pass

    json_path = repo_dir / json_name
    if json_path.is_file():
        try:
            cookies = _filter_valid_cookies(json.loads(json_path.read_text(encoding="utf-8")))
            if cookies:
                return cookies
        except Exception:
            pass

    return []


def _fingerprint_cookies(cookies: list[dict[str, Any]]) -> str:
    items = sorted(
        (str(c.get("domain") or ""), str(c.get("name") or ""), str(c.get("value") or ""))
        for c in cookies
    )
    payload = json.dumps(items, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def list_available_vsin_cookie_jars(repo_dir: Path) -> list[tuple[str, list[dict[str, Any]]]]:
    """
    Returns distinct non-empty `(slot, cookies)` jars found in `repo_dir`,
    deduplicating jars whose `(domain, name, value)` contents match identically.
    """
    jars: list[tuple[str, list[dict[str, Any]]]] = []
    seen_fingerprints: set[str] = set()
    for slot, pkl_name, json_name in CANDIDATE_COOKIE_JARS:
        cookies = _load_cookie_file_pair(Path(repo_dir), pkl_name, json_name)
        if not cookies:
            continue
        fp = _fingerprint_cookies(cookies)
        if fp in seen_fingerprints:
            continue
        seen_fingerprints.add(fp)
        jars.append((slot, cookies))
    return jars


def _read_last_slot(repo_dir: Path) -> str | None:
    state_path = Path(repo_dir) / ROTATION_STATE_FILENAME
    if not state_path.is_file():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            slot = data.get("last_slot")
            return str(slot) if slot else None
    except Exception:
        pass
    return None


def _write_last_slot(repo_dir: Path, slot: str) -> None:
    state_path = Path(repo_dir) / ROTATION_STATE_FILENAME
    try:
        state_path.write_text(
            json.dumps(
                {
                    "last_slot": slot,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


def select_vsin_cookie_jar(
    repo_dir: Path,
    rotate: bool = True,
    exclude_slots: Iterable[str] | None = None,
) -> tuple[str | None, list[dict[str, Any]]]:
    """
    Selects a VSiN cookie jar from `repo_dir`.
    - If 1 jar is available, returns it directly.
    - If 2+ distinct jars are available and `rotate=True`, advances round-robin
      past `last_slot` in `vsin_cookie_rotation.json` and persists the new cursor.
    """
    jars = list_available_vsin_cookie_jars(repo_dir)
    if exclude_slots:
        excluded = {str(s) for s in exclude_slots}
        filtered = [j for j in jars if j[0] not in excluded]
        if filtered:
            jars = filtered

    if not jars:
        return None, []
    if len(jars) == 1:
        return jars[0]

    if not rotate:
        return jars[0]

    slot_names = [s for s, _ in jars]
    last_slot = _read_last_slot(repo_dir)
    if last_slot in slot_names:
        next_idx = (slot_names.index(last_slot) + 1) % len(jars)
    else:
        next_idx = 0

    chosen_slot, chosen_cookies = jars[next_idx]
    _write_last_slot(repo_dir, chosen_slot)
    return chosen_slot, chosen_cookies


def apply_vsin_cookies_to_session(
    session: Any,
    repo_dir: Path,
    rotate: bool = True,
    exclude_slots: Iterable[str] | None = None,
    caller: str = "",
) -> str | None:
    """
    Loads the selected VSiN cookie jar onto a `requests.Session`-like object.
    Logs only the slot name and cookie count (never raw cookie values).
    """
    slot, cookies = select_vsin_cookie_jar(repo_dir, rotate=rotate, exclude_slots=exclude_slots)
    if not slot or not cookies:
        return None
    for c in cookies:
        try:
            session.cookies.set(c["name"], c["value"], domain=c.get("domain", ".vsin.com"))
        except Exception:
            continue
    prefix = f"[{caller}] " if caller else ""
    print(f"{prefix}[vsin-cookies] Loaded slot '{slot}' ({len(cookies)} cookies)", flush=True)
    return slot
