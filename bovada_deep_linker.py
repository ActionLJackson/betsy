#!/usr/bin/env python3
"""
bovada_deep_linker.py
---------------------
Resolves exact live Bovada match URLs and outcome IDs for NBA and Tennis
live alerts, and constructs `#betsy_outcome=<id>&betsy_stake=250` deep-links
that auto-populate the Bovada betslip with a $250 stake via the companion
Tampermonkey userscript (`betsy_bovada_autocart.user.js`).

Also provides `sanitize_betsy_outgoing_alert()` to block legacy `vegas.bet` URLs,
"Mad Martha" prompt artifacts, and uninformed raw deficit spam.
"""

from __future__ import annotations

import re
import time
import unicodedata
from typing import Any, Dict, List, Optional
import urllib.parse

import requests

BOVADA_COUPON_BASE = "https://www.bovada.lv/services/sports/event/coupon/events/A/description"
BOVADA_V2_EVENTS_BASE = "https://www.bovada.lv/services/sports/event/v2/events/A/description"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

SPORT_TO_BOVADA_PATH = {
    "NBA": "basketball/nba",
    "BASKETBALL": "basketball/nba",
    "basketball/nba": "basketball/nba",
    "TEN": "tennis",
    "TENNIS": "tennis",
    "ATP": "tennis",
    "WTA": "tennis",
    "tennis": "tennis",
    "NFL": "football/nfl",
    "CFB": "football/college-football",
    "NCAAF": "football/college-football",
    "MLB": "baseball/mlb",
    "NHL": "hockey/nhl",
    "CBB": "basketball/college-basketball",
    "WNBA": "basketball/wnba",
    "SOC": "soccer",
    "UFC": "ufc-mma",
}

_BOVADA_COUPON_CACHE: Dict[str, Dict[str, Any]] = {}


def _norm_token(text: str) -> str:
    """Strips accents/punctuation and returns lowercase last name or primary team token."""
    clean = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    clean = re.sub(r"\([^)]*\)", " ", clean)
    clean = re.sub(r"[^a-zA-Z0-9\s]", " ", clean).lower().strip()
    parts = [p for p in clean.split() if len(p) > 1 and p not in ("jr", "sr", "ii", "iii")]
    return parts[-1] if parts else clean


def _norm_all_tokens(text: str) -> List[str]:
    clean = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    clean = re.sub(r"\([^)]*\)", " ", clean)
    clean = re.sub(r"[^a-zA-Z0-9\s]", " ", clean).lower().strip()
    return [p for p in clean.split() if len(p) > 1 and p not in ("jr", "sr", "ii", "iii")]


def _fetch_bovada_event_groups(sport_path: str, live_only: bool = True) -> List[Dict[str, Any]]:
    cache_key = f"{sport_path}:{'live' if live_only else 'all'}"
    now_ts = time.time()
    cached = _BOVADA_COUPON_CACHE.get(cache_key)
    if cached and (now_ts - cached["ts"]) <= 20.0:
        return cached["groups"]

    groups: List[Dict[str, Any]] = []
    urls_to_try = [
        f"{BOVADA_COUPON_BASE}/{sport_path}?marketFilterId=def&liveOnly={'true' if live_only else 'false'}&lang=en",
        f"{BOVADA_V2_EVENTS_BASE}/{sport_path}?marketFilterId=def&lang=en",
    ]
    for url in urls_to_try:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=8)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list) and data:
                    groups = data
                    break
        except Exception:
            continue

    _BOVADA_COUPON_CACHE[cache_key] = {"ts": now_ts, "groups": groups}
    return groups


def resolve_bovada_live_link(
    sport_path: str,
    target_name: str,
    opponent_name: str = "",
    market_type: str = "moneyline",  # 'moneyline', 'spread', or 'total'
    stake_usd: int = 250,
) -> Dict[str, Any]:
    """
    Queries Bovada's live coupon API (with fallback to full event feed) to find the exact
    match URL and outcome ID.
    - sport_path: 'tennis' or 'basketball/nba' (or sport code like 'TEN', 'NBA')
    - target_name: e.g. 'Alcaraz' or 'Celtics' or 'Boston Celtics'
    - opponent_name: e.g. 'Rublev' or 'Pacers' (optional for verification)
    - market_type: 'moneyline', 'spread', or 'total'
    - stake_usd: Wager amount to pre-fill in the Bovada cart (default: 250)
    """
    resolved_path = SPORT_TO_BOVADA_PATH.get(sport_path, SPORT_TO_BOVADA_PATH.get(str(sport_path).upper(), sport_path))
    fallback_url = f"https://www.bovada.lv/sports/{resolved_path}"
    target_tok = _norm_token(target_name)
    opp_tok = _norm_token(opponent_name) if opponent_name else ""
    target_tokens = set(_norm_all_tokens(target_name))
    opp_tokens = set(_norm_all_tokens(opponent_name)) if opponent_name else set()

    for live_flag in (True, False):
        groups = _fetch_bovada_event_groups(resolved_path, live_only=live_flag)
        for group in groups:
            for ev in group.get("events", []) or []:
                desc = (ev.get("description") or "").lower()
                desc_tokens = set(_norm_all_tokens(desc))

                # Check if target team/player is in the event description
                target_matched = (target_tok and target_tok in desc) or bool(target_tokens & desc_tokens)
                if not target_matched:
                    continue
                if opp_tok and opp_tok not in desc and not (opp_tokens & desc_tokens):
                    continue

                ev_link = (ev.get("link") or "").strip()
                if ev_link.startswith("http"):
                    full_match_url = ev_link.split("#", 1)[0]
                elif ev_link.startswith("/sports"):
                    full_match_url = f"https://www.bovada.lv{ev_link}"
                elif ev_link:
                    full_match_url = f"https://www.bovada.lv/sports{ev_link}"
                else:
                    full_match_url = fallback_url

                outcome_id = None
                live_price = None
                live_handicap = None

                # Search displayGroups -> markets -> outcomes for the main game market
                for dg in ev.get("displayGroups", []) or []:
                    for mkt in dg.get("markets", []) or []:
                        mkt_desc = (mkt.get("description") or "").lower()
                        period_desc = ((mkt.get("period") or {}).get("description") or "").lower()

                        # Ensure we grab the full Match / Game line (not a single game/quarter prop)
                        if any(q in period_desc for q in ("quarter", "half", "set", "game", "point")) and period_desc not in (
                            "live match",
                            "match",
                            "live game",
                            "game",
                            "full time",
                            "regulation",
                        ):
                            continue

                        is_target_mkt = False
                        if market_type == "moneyline" and ("moneyline" in mkt_desc or "winner" in mkt_desc):
                            is_target_mkt = True
                        elif market_type == "spread" and ("spread" in mkt_desc or "handicap" in mkt_desc or "puck line" in mkt_desc or "run line" in mkt_desc):
                            is_target_mkt = True
                        elif market_type == "total" and ("total" in mkt_desc or "over/under" in mkt_desc):
                            is_target_mkt = True

                        if not is_target_mkt:
                            continue

                        for out in mkt.get("outcomes", []) or []:
                            out_desc = (out.get("description") or "").lower()
                            out_tokens = set(_norm_all_tokens(out_desc))
                            if (target_tok and target_tok in out_desc) or bool(target_tokens & out_tokens):
                                outcome_id = out.get("id")
                                price_obj = out.get("price") or {}
                                live_price = price_obj.get("american")
                                live_handicap = price_obj.get("handicap")
                                break
                        if outcome_id:
                            break
                    if outcome_id:
                        break

                # Append the custom hash parameters for the Tampermonkey auto-cart script
                hash_params: Dict[str, Any] = {
                    "betsy_target": target_tok,
                    "betsy_market": market_type,
                    "betsy_stake": int(stake_usd),
                }
                if outcome_id:
                    hash_params["betsy_outcome"] = outcome_id

                deep_link = f"{full_match_url}#{urllib.parse.urlencode(hash_params)}"
                return {
                    "matched": True,
                    "deep_link": deep_link,
                    "match_url": full_match_url,
                    "outcome_id": outcome_id,
                    "live_american_odds": live_price,
                    "live_handicap": live_handicap,
                }

    # Fallback if match is temporarily suspended or not yet in coupon
    hash_params = {
        "betsy_target": target_tok,
        "betsy_market": market_type,
        "betsy_stake": int(stake_usd),
    }
    return {
        "matched": False,
        "deep_link": f"{fallback_url}#{urllib.parse.urlencode(hash_params)}",
        "match_url": fallback_url,
        "outcome_id": None,
        "live_american_odds": None,
        "live_handicap": None,
    }


def sanitize_betsy_outgoing_alert(alert_text: str, has_verified_edge: bool = True) -> Optional[str]:
    """
    Final outbound guardrail for Betsy Slack/Telegram/Web alerts:
    1. Blocks any uninformed "down 15+" or "down 0-1 sets" alert that lacks a verified
       Shot Quality / SofaScore telemetry edge (`has_verified_edge=False`).
    2. Strips/blocks any "Mad Martha" legacy persona artifacts.
    3. Replaces any legacy `vegas.bet` URLs with `bovada.lv`.
    """
    if not has_verified_edge:
        return None  # Drop uninformed score-only alerts completely

    cleaned = re.sub(r"(?i)mad\s+martha[:\s-]*", "", alert_text or "")
    cleaned = re.sub(r"https?://(?:www\.)?vegas\.bet[^\s)>\]]*", "https://www.bovada.lv/sports", cleaned)
    return cleaned.strip()


if __name__ == "__main__":
    print("Testing Bovada Deep Linker...")
    res_nba = resolve_bovada_live_link("basketball/nba", "Thunder", "Nuggets", market_type="spread", stake_usd=250)
    print("NBA Deep Link:", res_nba)
    res_ten = resolve_bovada_live_link("tennis", "Alcaraz", "", market_type="moneyline", stake_usd=250)
    print("Tennis Deep Link:", res_ten)
