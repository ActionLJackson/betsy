#!/usr/bin/env python3
"""
slack_alert_reactions.py

Reacts directly on posted Slack game alert messages across sport channels
(#nfl, #nba, #cfb, #hockey, #mlb, #wnba, #cbb, #world-cup, #euro, #ufc, #tennis,
#betsy-live, #goldmine-props) with ✅ (`white_check_mark`) or ❌ (`x`)
(or `heavy_minus_sign` on PUSH) as games finish.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
import re
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from post_slack import (
    CHANNEL_ID_MAP,
    LEGACY_SLACK_TOKEN_ENVS,
    PICKALERTS_SLACK_TOKEN_ENVS,
    first_env_value,
    load_dotenv,
)
from slack_sdk import WebClient

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
ALERT_TS_MAP_FILE = os.path.join(REPO_DIR, "sent_alert_slack_ts.json")
REACTED_STATE_FILE = os.path.join(REPO_DIR, "reacted_alert_messages.json")


def load_json_file(path: str) -> Dict[str, Any]:
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_json_file(path: str, data: Dict[str, Any]) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
    except Exception as exc:
        print(f"[slack_alert_reactions] Warning saving {path}: {exc}")


def record_posted_alert_ts(
    group_key: str,
    channel_name: str,
    msg_ts: str,
    gid: int,
    market: str,
    pick: str,
    snap_id: Optional[str] = None,
) -> None:
    if not msg_ts or not channel_name:
        return
    clean_ch = channel_name.lstrip("#")
    if clean_ch == "betsy-knn":
        return
    data = load_json_file(ALERT_TS_MAP_FILE)
    data[group_key] = {
        "channel": clean_ch,
        "channel_id": CHANNEL_ID_MAP.get(clean_ch, clean_ch),
        "ts": str(msg_ts),
        "gid": int(gid),
        "market": str(market),
        "pick": str(pick),
        "snap_id": str(snap_id) if snap_id else None,
        "recorded_at": datetime.now(ZoneInfo("America/New_York")).isoformat(),
    }
    save_json_file(ALERT_TS_MAP_FILE, data)


def _emoji_for_outcome(outcome: str) -> Optional[str]:
    out = (outcome or "").upper()
    if out == "WIN":
        return "white_check_mark"
    if out == "LOSS":
        return "x"
    if out == "PUSH":
        return "heavy_minus_sign"
    return None


def _get_slack_client() -> Optional[WebClient]:
    load_dotenv(os.path.join(REPO_DIR, ".env"))
    load_dotenv(os.path.join(REPO_DIR, ".env.local"))
    load_dotenv(os.path.join(REPO_DIR, "django", ".env"))
    token, _ = first_env_value(PICKALERTS_SLACK_TOKEN_ENVS + LEGACY_SLACK_TOKEN_ENVS)
    if not token:
        return None
    return WebClient(token=token)


def _msg_blob(msg: Dict[str, Any]) -> str:
    txt = str(msg.get("text") or "")
    blks = json.dumps(msg.get("blocks") or [])
    return f"{txt}\n{blks}".lower()


def sync_reactions_for_alert_records(
    graded_records: List[Dict[str, Any]],
    sport_channel_fn,
    dry_run: bool = False,
    lookback_days: int = 4,
) -> int:
    """
    Reacts ✅ / ❌ on Slack alert messages for graded sport-channel records.
    Uses `sent_alert_slack_ts.json` first, falling back to recent `conversations_history`
    matching on `snap_id` or `away` + `home` + `market/pick`.
    """
    cutoff_date = (datetime.now(ZoneInfo("America/New_York")) - timedelta(days=lookback_days)).date()
    eligible = [
        r for r in graded_records
        if r.get("date") and r["date"] >= cutoff_date
        and r.get("outcome") in ("WIN", "LOSS", "PUSH")
        and (r.get("passes_active_rules") or r.get("in_sport_channel"))
    ]
    if not eligible:
        return 0

    ts_map = load_json_file(ALERT_TS_MAP_FILE)
    reacted = load_json_file(REACTED_STATE_FILE)

    client = None if dry_run else _get_slack_client()
    if not dry_run and client is None:
        return 0

    history_cache: Dict[str, List[Dict[str, Any]]] = {}
    oldest_ts = str((datetime.now(ZoneInfo("America/New_York")) - timedelta(days=lookback_days + 1)).timestamp())

    def _get_history(ch_id: str) -> List[Dict[str, Any]]:
        if ch_id in history_cache:
            return history_cache[ch_id]
        if dry_run or not client:
            history_cache[ch_id] = []
            return []
        try:
            resp = client.conversations_history(channel=ch_id, oldest=oldest_ts, limit=150)
            msgs = resp.get("messages") or []
            history_cache[ch_id] = msgs
            return msgs
        except Exception:
            history_cache[ch_id] = []
            return []

    added_count = 0
    changed_state = False

    for r in eligible:
        gid = r.get("gid")
        mkt = str(r.get("market") or "").lower()
        pck = str(r.get("pick") or "").lower()
        group_key = f"{gid}_{mkt}_{pck}"
        emoji = _emoji_for_outcome(str(r.get("outcome") or ""))
        if not emoji:
            continue

        if reacted.get(group_key) == emoji:
            continue

        ch_name = sport_channel_fn(r.get("sport") or "").lstrip("#")
        ch_id = CHANNEL_ID_MAP.get(ch_name)
        if not ch_id:
            continue

        saved = ts_map.get(group_key) or {}
        target_ts = saved.get("ts")
        target_ch_id = saved.get("channel_id") or ch_id

        if not target_ts and not dry_run:
            msgs = _get_history(ch_id)
            snap_id = str(r.get("snap_id") or "").lower()
            away_low = str(r.get("away") or "").lower()
            home_low = str(r.get("home") or "").lower()
            for m in msgs:
                blob = _msg_blob(m)
                if snap_id and len(snap_id) >= 8 and snap_id in blob:
                    target_ts = m.get("ts")
                    break
                if away_low and home_low and away_low in blob and home_low in blob:
                    if mkt == "total":
                        if pck in blob and ("total" in blob or "over" in blob or "under" in blob):
                            target_ts = m.get("ts")
                            break
                    else:
                        team_token = home_low.split()[-1] if "home" in pck else away_low.split()[-1]
                        if len(team_token) >= 3 and f"take {team_token}" in blob or team_token in blob:
                            target_ts = m.get("ts")
                            break

        if not target_ts:
            continue

        if dry_run:
            print(f"[slack_alert_reactions] [dry-run] Would react :{emoji}: on #{ch_name} ts={target_ts} ({group_key})")
            added_count += 1
            continue

        try:
            client.reactions_add(channel=target_ch_id, name=emoji, timestamp=str(target_ts))
            reacted[group_key] = emoji
            changed_state = True
            added_count += 1
        except Exception as exc:
            if "already_reacted" in str(exc):
                reacted[group_key] = emoji
                changed_state = True

    if changed_state and not dry_run:
        save_json_file(REACTED_STATE_FILE, reacted)

    return added_count


def sync_reactions_for_custom_items(
    channel_name: str,
    items: List[Dict[str, Any]],
    dry_run: bool = False,
    lookback_days: int = 4,
) -> int:
    """
    Reacts ✅ / ❌ on arbitrary Slack channel alert messages (e.g. #betsy-live, #goldmine-props)
    using an item's `slack_ts` or matching `match_tokens` against recent channel history.
    Each item dict expects: `key` (str), `outcome` ("WIN"/"LOSS"/"PUSH"), optional `slack_ts`,
    and optional `match_tokens` (list of substrings that must all appear in the message).
    """
    if not items:
        return 0
    clean_ch = channel_name.lstrip("#")
    ch_id = CHANNEL_ID_MAP.get(clean_ch)
    if not ch_id:
        return 0

    reacted = load_json_file(REACTED_STATE_FILE)
    client = None if dry_run else _get_slack_client()
    if not dry_run and client is None:
        return 0

    msgs: Optional[List[Dict[str, Any]]] = None
    oldest_ts = str((datetime.now(ZoneInfo("America/New_York")) - timedelta(days=lookback_days + 1)).timestamp())

    added_count = 0
    changed_state = False

    for item in items:
        rkey = f"{clean_ch}:{item.get('key')}"
        emoji = _emoji_for_outcome(str(item.get("outcome") or ""))
        if not emoji or reacted.get(rkey) == emoji:
            continue

        target_ts = item.get("slack_ts")
        if not target_ts and not dry_run:
            if msgs is None:
                try:
                    resp = client.conversations_history(channel=ch_id, oldest=oldest_ts, limit=150)
                    msgs = resp.get("messages") or []
                except Exception:
                    msgs = []
            tokens = [str(t).lower().strip() for t in (item.get("match_tokens") or []) if t and len(str(t).strip()) >= 2]
            if tokens:
                for m in msgs:
                    blob = _msg_blob(m)
                    if all(tok in blob for tok in tokens):
                        target_ts = m.get("ts")
                        break

        if not target_ts:
            continue

        if dry_run:
            print(f"[slack_alert_reactions] [dry-run] Would react :{emoji}: on #{clean_ch} ts={target_ts} ({rkey})")
            added_count += 1
            continue

        try:
            client.reactions_add(channel=ch_id, name=emoji, timestamp=str(target_ts))
            reacted[rkey] = emoji
            changed_state = True
            added_count += 1
        except Exception as exc:
            if "already_reacted" in str(exc):
                reacted[rkey] = emoji
                changed_state = True

    if changed_state and not dry_run:
        save_json_file(REACTED_STATE_FILE, reacted)

    return added_count

