#!/usr/bin/env python3
"""
update_playerprops_splits.py

Fetches public betting splits from PlayerProps.ai's REST API:
    https://playerprops.ai/api/betprops/v2/betting-splits?dateFrom=...&dateTo=...

Features:
1. Day-by-day REST API fetching using US Eastern midnight-to-midnight UTC ISO bounds
   (e.g. dateFrom=2026-10-01T04:00:00.000Z&dateTo=2026-10-02T04:00:00.000Z).
2. Saves a gzipped JSON archive of every day's API response in:
   cache_playerprops/playerprops_splits_YYYY-MM-DD.json.gz
   (and optionally packs a combined tar.gz archive).
3. Backfills historical data all the way back to 2025-02-26 (earliest date in PlayerProps.ai API).
4. Matches games to sports.data (and sports.tennis for unlinked tennis) via:
   - Primary: sourceEventId numeric suffix matching dk_id (e.g. TEN34850137, SOC34706433, UFC34850938).
   - Fallback: sports.team_translations + PlayerProps team map + sport-specific team aliases.
5. Strictly UPDATE-only (never INSERTs new games into sports.data, per Golden Ingestion Rule).
6. Populates 6 columns on sports.data (and sports.tennis):
   - cash_pp, tickets_pp (Spread away-oriented %)
   - cash_pp_t, tickets_pp_t (Total Over-oriented %)
   - cash_pp_ml, tickets_pp_ml (Moneyline away-oriented %)
"""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as dtime, timedelta, timezone
import gzip
import json
import os
from pathlib import Path
import re
import sys
import tarfile
import unicodedata
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.extras

from dk_splits_db import ensure_pp_split_columns

try:
    from playerprops_team_map import PLAYERPROPS_TEAM_MAP
except ImportError:
    PLAYERPROPS_TEAM_MAP = {}

try:
    from cfb_team_map import generate_dynamic_cfb_aliases
except ImportError:
    generate_dynamic_cfb_aliases = None

try:
    from mlb_team_map import normalize_mlb_team, mlb_team_aliases
except ImportError:
    normalize_mlb_team = None
    mlb_team_aliases = None

try:
    from nhl_team_map import normalize_nhl_team, nhl_team_aliases
except ImportError:
    normalize_nhl_team = None
    nhl_team_aliases = None


API_URL = "https://playerprops.ai/api/betprops/v2/betting-splits"
EARLIEST_BACKFILL_DATE = date(2025, 2, 26)
EASTERN = ZoneInfo("America/New_York")
DB_DSN = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
REPO_DIR = Path(__file__).resolve().parent
CACHE_DIR = REPO_DIR / "cache_playerprops"


SPORT_LEAGUE_TO_BOARD_SPORT = {
    ("Football", "NFL"): "NFL",
    ("Football", "CFB"): "CFB",
    ("Football", "NCAAF"): "CFB",
    ("Football", "CFL"): "CFL",
    ("Football", "UFL"): "UFL",
    ("Basketball", "NBA"): "NBA",
    ("Basketball", "WNBA"): "WNBA",
    ("Basketball", "CBB"): "CBB",
    ("Basketball", "NCAAB"): "CBB",
    ("Basketball", "WCBB"): "WCBB",
    ("Baseball", "MLB"): "MLB",
    ("Baseball", "College Baseball"): "CBASE",
    ("Baseball", "Japan NPB"): "NPB",
    ("Baseball", "South Korean KBO"): "KBO",
    ("Baseball", "Taiwan - CPBL"): "CPB",
    ("Hockey", "NHL"): "NHL",
    ("Hockey", "AHL"): "AHL",
    ("MMA", "UFC"): "UFC",
    ("MMA", "PFL"): "PFL",
    ("Boxing", "Boxing"): "BOX",
}


def map_board_sport(pp_sport: str, pp_league: str) -> str:
    s = (pp_sport or "").strip()
    lg = (pp_league or "").strip()
    if (s, lg) in SPORT_LEAGUE_TO_BOARD_SPORT:
        return SPORT_LEAGUE_TO_BOARD_SPORT[(s, lg)]
    s_low = s.lower()
    lg_low = lg.lower()
    if s_low == "tennis" or "atp" in lg_low or "wta" in lg_low or "challenger" in lg_low or "itf" in lg_low:
        if "tt elite" in lg_low or "czech republic pro league" in lg_low or "table tennis" in lg_low:
            return "TT"
        return "TEN"
    if s_low == "soccer":
        return "SOC"
    if s_low == "mma" or "ufc" in lg_low:
        return "UFC"
    if s_low == "boxing":
        return "BOX"
    if s_low == "hockey":
        return "NHL" if lg_low == "nhl" else "AHL"
    if s_low == "baseball":
        if "npb" in lg_low:
            return "NPB"
        if "kbo" in lg_low:
            return "KBO"
        if "cpbl" in lg_low:
            return "CPB"
        return "MLB"
    if s_low == "basketball":
        if lg_low == "nba":
            return "NBA"
        if lg_low == "wnba":
            return "WNBA"
        if lg_low in ("cbb", "ncaab"):
            return "CBB"
        return "EUR"
    if s_low == "football":
        if lg_low == "nfl":
            return "NFL"
        if lg_low in ("cfb", "ncaaf"):
            return "CFB"
        if lg_low == "cfl":
            return "CFL"
    return lg.upper()[:10] or s.upper()[:10]


def norm_alnum(text: str) -> str:
    if not text:
        return ""
    nfkd = unicodedata.normalize("NFKD", str(text))
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    s = ascii_str.upper()
    s = re.sub(r"\[.*?\]|\(.*?\)", " ", s)
    s = re.sub(r"\bST\b", "STATE", s)
    s = re.sub(r"\bINTL\b", "INTERNATIONAL", s)
    s = re.sub(r"\bMID\b", "MIDDLE", s)
    s = re.sub(r"\bTENN\b", "TENNESSEE", s)
    return re.sub(r"[^A-Z0-9]", "", s)


def day_utc_window(target_date: date) -> tuple[str, str]:
    """Compute US Eastern midnight-to-midnight converted to UTC ISO .000Z strings."""
    start_et = datetime.combine(target_date, dtime(0, 0, 0), tzinfo=EASTERN)
    end_et = start_et + timedelta(days=1)
    df = start_et.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    dt = end_et.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return df, dt


def cache_path_for_date(target_date: date, cache_dir: Path = CACHE_DIR) -> Path:
    return cache_dir / f"playerprops_splits_{target_date.isoformat()}.json.gz"


def fetch_day_payload(
    target_date: date,
    cache_dir: Path = CACHE_DIR,
    use_cache: bool = True,
    timeout: int = 30,
) -> dict:
    cache_dir.mkdir(parents=True, exist_ok=True)
    gz_path = cache_path_for_date(target_date, cache_dir)
    today_et = datetime.now(EASTERN).date()

    # Use cached .json.gz for past dates if requested and present
    if use_cache and target_date < (today_et - timedelta(days=1)) and gz_path.is_file() and gz_path.stat().st_size > 20:
        try:
            with gzip.open(gz_path, "rt", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    df, dt = day_utc_window(target_date)
    qs = urllib.parse.urlencode({"dateFrom": df, "dateTo": dt})
    url = f"{API_URL}?{qs}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) BetsySplitsBot/1.0",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_bytes = resp.read()
        payload = json.loads(raw_bytes.decode("utf-8"))

    payload["_fetched_date"] = target_date.isoformat()
    payload["_dateFrom"] = df
    payload["_dateTo"] = dt

    tmp_path = gz_path.with_suffix(".tmp.gz")
    with gzip.open(tmp_path, "wt", encoding="utf-8") as f:
        json.dump(payload, f)
    os.replace(tmp_path, gz_path)
    return payload


def extract_numeric_source_id(event: dict) -> str | None:
    for key in ("sourceEventId", "eventId", "id"):
        val = str(event.get(key) or "").strip()
        if not val:
            continue
        if "_" in val:
            suffix = val.rsplit("_", 1)[-1].strip()
            if suffix.isdigit() and len(suffix) >= 6:
                return suffix
        elif val.isdigit() and len(val) >= 6:
            return val
    return None


def extract_away_home_teams(event: dict) -> tuple[str | None, str | None]:
    markets = event.get("markets") or {}
    card_info = event.get("cardInfo") or {}
    trends = event.get("TRENDS") or {}
    for container in (markets, card_info, trends):
        for mkt_key in ("SPREAD", "spread", "MONEYLINE", "moneyline"):
            mkt = container.get(mkt_key) or {}
            away_obj = mkt.get("away") or {}
            home_obj = mkt.get("home") or {}
            a_name = str(away_obj.get("teamName") or "").strip()
            h_name = str(home_obj.get("teamName") or "").strip()
            if a_name and h_name and a_name != h_name:
                return a_name, h_name

    teams = event.get("teams")
    if isinstance(teams, list) and len(teams) >= 2:
        return str(teams[0]).strip(), str(teams[1]).strip()
    if isinstance(teams, dict):
        return str(teams.get("away") or "").strip() or None, str(teams.get("home") or "").strip() or None
    return None, None


def extract_market_splits(event: dict) -> dict | None:
    """
    Returns raw away/home/over percentages from the event:
      sp_away_tix, sp_home_tix, sp_away_cash, sp_home_cash
      ml_away_tix, ml_home_tix, ml_away_cash, ml_home_cash
      tot_over_tix, tot_over_cash
    """
    markets = event.get("markets") or {}
    card_info = event.get("cardInfo") or {}
    trends = event.get("TRENDS") or {}

    def _get_mkt(name: str) -> dict:
        return (
            markets.get(name)
            or markets.get(name.lower())
            or card_info.get(name)
            or card_info.get(name.lower())
            or trends.get(name)
            or trends.get(name.lower())
            or {}
        )

    def _valid_pair(side1: dict, side2: dict) -> tuple[int | None, int | None, int | None, int | None]:
        if not side1 or not side2:
            return None, None, None, None
        b1 = side1.get("betPercent")
        b2 = side2.get("betPercent")
        h1 = side1.get("handlePercent")
        h2 = side2.get("handlePercent")
        try:
            b1_i = int(round(float(b1))) if b1 is not None else None
            b2_i = int(round(float(b2))) if b2 is not None else None
            h1_i = int(round(float(h1))) if h1 is not None else None
            h2_i = int(round(float(h2))) if h2 is not None else None
        except (TypeError, ValueError):
            return None, None, None, None
        if (b1_i or 0) + (b2_i or 0) == 0 and (h1_i or 0) + (h2_i or 0) == 0:
            return None, None, None, None
        return b1_i, b2_i, h1_i, h2_i

    sp = _get_mkt("SPREAD")
    sp_a_tix, sp_h_tix, sp_a_cash, sp_h_cash = _valid_pair(sp.get("away") or {}, sp.get("home") or {})

    ml = _get_mkt("MONEYLINE")
    ml_a_tix, ml_h_tix, ml_a_cash, ml_h_cash = _valid_pair(ml.get("away") or {}, ml.get("home") or {})

    tot = _get_mkt("TOTAL")
    tot_o_tix, _, tot_o_cash, _ = _valid_pair(tot.get("over") or {}, tot.get("under") or {})

    if all(v is None for v in (sp_a_tix, sp_a_cash, ml_a_tix, ml_a_cash, tot_o_tix, tot_o_cash)):
        return None

    return {
        "sp_away_tix": sp_a_tix,
        "sp_home_tix": sp_h_tix,
        "sp_away_cash": sp_a_cash,
        "sp_home_cash": sp_h_cash,
        "ml_away_tix": ml_a_tix,
        "ml_home_tix": ml_h_tix,
        "ml_away_cash": ml_a_cash,
        "ml_home_cash": ml_h_cash,
        "tot_over_tix": tot_o_tix,
        "tot_over_cash": tot_o_cash,
    }


def load_team_translations(cursor) -> dict[tuple[str, str], set[str]]:
    """
    Loads sports.team_translations into a bidirectional lookup dictionary:
      (sport_upper, normalized_name) -> set of translated/alias strings
      plus ('ANY', normalized_name) -> set of translated/alias strings
    """
    cursor.execute("SELECT sport, raw_name, translated_name FROM sports.team_translations;")
    mapping: dict[tuple[str, str], set[str]] = defaultdict(set)
    for sport, raw_name, translated_name in cursor.fetchall():
        sp = (sport or "ANY").strip().upper()
        r_clean = (raw_name or "").strip()
        t_clean = (translated_name or "").strip()
        if not r_clean or not t_clean:
            continue
        for k_sp in (sp, "ANY"):
            mapping[(k_sp, r_clean.upper())].add(t_clean.upper())
            mapping[(k_sp, norm_alnum(r_clean))].add(t_clean.upper())
            mapping[(k_sp, norm_alnum(r_clean))].add(norm_alnum(t_clean))
            mapping[(k_sp, t_clean.upper())].add(r_clean.upper())
            mapping[(k_sp, norm_alnum(t_clean))].add(norm_alnum(r_clean))
    return mapping


def expand_team_aliases(
    raw_team: str,
    board_sport: str,
    pp_league: str,
    translations: dict[tuple[str, str], set[str]],
) -> tuple[set[str], set[str]]:
    """
    Returns (exact_upper_aliases, normalized_alnum_aliases) for a PlayerProps team code/name.
    Combines:
      1. Raw team string
      2. PlayerProps team map (CBB, CFB, NFL, MLB, NBA, WNBA, NHL, EPL)
      3. Sport-specific board nicknames / codes (NFL, NBA, WNBA, MLB, NHL, CFB)
      4. sports.team_translations table
    """
    exact = set()
    alnum = set()
    if not raw_team:
        return exact, alnum

    t = raw_team.strip()
    exact.add(t.upper())
    alnum.add(norm_alnum(t))

    # 1. Check PLAYERPROPS_TEAM_MAP
    map_keys = [pp_league, board_sport]
    if board_sport in ("CFB", "CBB"):
        map_keys.extend(["CFB", "CBB"])
    for map_key in map_keys:
        if map_key and map_key in PLAYERPROPS_TEAM_MAP:
            submap = PLAYERPROPS_TEAM_MAP[map_key]
            mapped = submap.get(t) or submap.get(t.upper())
            if mapped:
                exact.add(mapped.upper())
                alnum.add(norm_alnum(mapped))
                # For NBA, NFL, WNBA: board often uses nickname (last word, or Trailblazers / 76ers)
                if board_sport in ("NFL", "NBA", "WNBA"):
                    words = mapped.split()
                    if words:
                        exact.add(words[-1].upper())
                        alnum.add(norm_alnum(words[-1]))
                    if len(words) >= 2:
                        last_two = f"{words[-2]} {words[-1]}"
                        exact.add(last_two.upper())
                        alnum.add(norm_alnum(last_two))
                        exact.add(f"{words[-2]}{words[-1]}".upper())

    # 2. Sport-specific helpers
    if board_sport == "MLB":
        if t.upper() == "ATH":
            exact.update(["OAK", "ATH", "ATHLETICS", "OAKLAND ATHLETICS"])
        if normalize_mlb_team:
            norm_code = normalize_mlb_team(t)
            if norm_code:
                exact.add(norm_code.upper())
                alnum.add(norm_alnum(norm_code))
                if mlb_team_aliases:
                    for a in mlb_team_aliases(norm_code):
                        exact.add(a.upper())
                        alnum.add(norm_alnum(a))
    elif board_sport == "NHL":
        if normalize_nhl_team:
            for candidate in list(exact):
                norm_nhl = normalize_nhl_team(candidate)
                if norm_nhl:
                    exact.add(norm_nhl.upper())
                    alnum.add(norm_nhl.upper())
                    if nhl_team_aliases:
                        for a in nhl_team_aliases(norm_nhl):
                            exact.add(a.upper())
                            alnum.add(norm_alnum(a))
    elif board_sport in ("CFB", "CBB") and generate_dynamic_cfb_aliases:
        mapped_full = (
            (PLAYERPROPS_TEAM_MAP.get("CFB") or {}).get(t.upper())
            or (PLAYERPROPS_TEAM_MAP.get("CBB") or {}).get(t.upper())
            or ""
        )
        cfb_als = generate_dynamic_cfb_aliases(mapped_full, "", t)
        for a in cfb_als:
            exact.add(a.upper())
            alnum.add(norm_alnum(a))
        if mapped_full:
            for a in cfb_als:
                comb = f"{mapped_full} {a}".upper()
                exact.add(comb)
                alnum.add(norm_alnum(comb))

    # 3. Expand via sports.team_translations
    seed_items = list(exact) + list(alnum)
    for item in seed_items:
        for sp_key in (board_sport, "ANY"):
            for trans in translations.get((sp_key, item), ()):
                exact.add(trans.upper())
                alnum.add(norm_alnum(trans))

    alnum.discard("")
    return exact, alnum


def teams_match(
    db_team: str,
    db_team_alnum: str,
    pp_exact: set[str],
    pp_alnum: set[str],
    board_sport: str,
) -> bool:
    if not db_team:
        return False
    db_up = db_team.upper().strip()
    if db_up in pp_exact or (db_team_alnum and db_team_alnum in pp_alnum):
        return True

    # For Tennis / UFC / Boxing: match last names or person tokens
    if board_sport in ("TEN", "UFC", "BOX"):
        db_tokens = [w for w in re.findall(r"[A-Z0-9]+", db_up) if len(w) >= 2]
        if db_tokens:
            for cand in pp_exact:
                c_tokens = [w for w in re.findall(r"[A-Z0-9]+", cand) if len(w) >= 2]
                if c_tokens and db_tokens[-1] == c_tokens[-1] and db_tokens[0][0] == c_tokens[0][0]:
                    return True

    # For CFB / CBB / SOC: check prefix/school match if unambiguous length >= 6
    if board_sport in ("CFB", "CBB", "SOC", "NPB", "KBO", "CPB", "CFL"):
        for cand_alnum in pp_alnum:
            if len(cand_alnum) >= 6 and db_team_alnum.startswith(cand_alnum):
                return True
            if len(db_team_alnum) >= 6 and cand_alnum.startswith(db_team_alnum):
                return True
    return False


def match_and_prepare_updates(
    events: list[dict],
    db_rows_by_date: dict[date, list[dict]],
    db_rows_by_dk_suffix: dict[str, list[dict]],
    translations: dict[tuple[str, str], set[str]],
) -> tuple[list[tuple], list[tuple], int]:
    """
    Matches PlayerProps events against preloaded sports.data and sports.tennis rows.
    Returns (data_updates, tennis_updates, unmatched_count).
    Each update tuple is: (id, cash_pp, tickets_pp, cash_pp_t, tickets_pp_t, cash_pp_ml, tickets_pp_ml, new_date)
    """
    data_updates_by_id: dict[int, tuple] = {}
    tennis_updates_by_id: dict[int, tuple] = {}
    unmatched = 0

    for ev in events:
        raw_date_str = ev.get("date")
        if not raw_date_str:
            continue
        try:
            ev_dt_utc = datetime.fromisoformat(raw_date_str.replace("Z", "+00:00"))
            ev_dt_et = ev_dt_utc.astimezone(EASTERN)
            ev_date = ev_dt_et.date()
            ev_naive_et = ev_dt_et.replace(tzinfo=None)
        except Exception:
            continue

        board_sport = map_board_sport(ev.get("sport") or "", ev.get("league") or "")
        if board_sport == "TT":
            # Table tennis is not tracked in sports.data
            continue

        pp_away, pp_home = extract_away_home_teams(ev)
        if not pp_away or not pp_home:
            continue

        splits = extract_market_splits(ev)

        away_exact, away_alnum = expand_team_aliases(pp_away, board_sport, ev.get("league") or "", translations)
        home_exact, home_alnum = expand_team_aliases(pp_home, board_sport, ev.get("league") or "", translations)

        matched_row = None
        is_inverted = False

        # 1. Try matching by sourceEventId numeric suffix against dk_id
        num_id = extract_numeric_source_id(ev)
        if num_id and num_id in db_rows_by_dk_suffix:
            candidates = [
                r for r in db_rows_by_dk_suffix[num_id]
                if abs((r["game_date"] - ev_date).days) <= 2
            ]
            if candidates:
                matched_row = min(candidates, key=lambda r: abs((r["date"] - ev_naive_et).total_seconds()))
                # Check if PlayerProps listed teams in inverted order relative to sports.data
                if teams_match(matched_row["away_team"], matched_row["away_alnum"], home_exact, home_alnum, board_sport) and \
                   teams_match(matched_row["home_team"], matched_row["home_alnum"], away_exact, away_alnum, board_sport):
                    is_inverted = True
                else:
                    try:
                        from matchup_dedup_ai import check_matchup_orientation
                        ori = check_matchup_orientation(board_sport, matched_row["away_team"], matched_row["home_team"], pp_away, pp_home)
                        if ori is True:
                            is_inverted = True
                    except Exception:
                        pass

        # 2. Fallback: match by date + sport + team translations
        if matched_row is None:
            search_dates = [ev_date, ev_date - timedelta(days=1), ev_date + timedelta(days=1)]
            for d_cand in search_dates:
                day_rows = db_rows_by_date.get(d_cand, [])
                if not day_rows:
                    continue
                cand_matches = []
                for r in day_rows:
                    r_sport = r["sport_upper"]
                    if r_sport != board_sport and not (
                        (board_sport == "CFB" and r_sport in ("CFB", "NCAAF"))
                        or (board_sport == "CBB" and r_sport in ("CBB", "NCAAB"))
                        or (board_sport == "EUR" and r_sport in ("EUR", "EURO", "EUROLEAGUE"))
                        or (board_sport == "TEN" and r_sport.startswith("TEN"))
                        or (board_sport == "SOC" and r_sport.startswith("SOC"))
                        or (board_sport == "CBASE" and r_sport in ("CBASE", "COLLEGE BASEBALL", "CBA"))
                    ):
                        continue

                    if teams_match(r["away_team"], r["away_alnum"], away_exact, away_alnum, board_sport) and \
                       teams_match(r["home_team"], r["home_alnum"], home_exact, home_alnum, board_sport):
                        cand_matches.append((r, False))
                    elif teams_match(r["away_team"], r["away_alnum"], home_exact, home_alnum, board_sport) and \
                         teams_match(r["home_team"], r["home_alnum"], away_exact, away_alnum, board_sport):
                        cand_matches.append((r, True))
                    else:
                        try:
                            from matchup_dedup_ai import check_matchup_orientation
                            ori = check_matchup_orientation(board_sport, r["away_team"], r["home_team"], pp_away, pp_home)
                            if ori is False:
                                cand_matches.append((r, False))
                            elif ori is True:
                                cand_matches.append((r, True))
                        except Exception:
                            pass

                if cand_matches:
                    best_r, best_inv = min(
                        cand_matches,
                        key=lambda pair: (
                            0 if pair[0]["table"] == "data" else 1,
                            abs((pair[0]["date"] - ev_naive_et).total_seconds()),
                        ),
                    )
                    matched_row = best_r
                    is_inverted = best_inv
                    break

        if matched_row is None:
            unmatched += 1
            continue

        # Check if matched DB game is missing an accurate start time (set to 12:00 AM placeholder or unconfirmed)
        needs_start_time = (
            matched_row["date"].time() == dtime(0, 0)
            or not matched_row.get("start_time_confirmed")
        )
        new_date = None
        if needs_start_time and ev_naive_et and ev_naive_et.time() != dtime(0, 0):
            new_date = ev_naive_et
            # Update local matched_row representation in case another event references it
            matched_row["date"] = ev_naive_et
            matched_row["start_time_confirmed"] = True

        # Do not populate PlayerProps splits on Tennis or Soccer games
        if board_sport in ("TEN", "SOC") or matched_row["sport_upper"].startswith(("TEN", "SOC")):
            splits = None

        # Orient splits to match sports.data convention (Away team % for spread/ML, Over % for total)
        if splits is not None:
            if is_inverted:
                tickets_pp = splits["sp_home_tix"]
                cash_pp = splits["sp_home_cash"]
                tickets_pp_ml = splits["ml_home_tix"]
                cash_pp_ml = splits["ml_home_cash"]
            else:
                tickets_pp = splits["sp_away_tix"]
                cash_pp = splits["sp_away_cash"]
                tickets_pp_ml = splits["ml_away_tix"]
                cash_pp_ml = splits["ml_away_cash"]

            tickets_pp_t = splits["tot_over_tix"]
            cash_pp_t = splits["tot_over_cash"]

            # Skip redundant splits where DraftKings already has identical (<=1% diff) percentages
            dk_tix = matched_row.get("tickets_dk")
            dk_cash = matched_row.get("cash_dk")
            if dk_tix is not None and dk_cash is not None and tickets_pp is not None and cash_pp is not None:
                if abs(int(tickets_pp) - int(dk_tix)) <= 1 and abs(int(cash_pp) - int(dk_cash)) <= 1:
                    tickets_pp = None
                    cash_pp = None

            dk_tix_t = matched_row.get("tickets_dk_t")
            dk_cash_t = matched_row.get("cash_dk_t")
            if dk_tix_t is not None and dk_cash_t is not None and tickets_pp_t is not None and cash_pp_t is not None:
                if abs(int(tickets_pp_t) - int(dk_tix_t)) <= 1 and abs(int(cash_pp_t) - int(dk_cash_t)) <= 1:
                    tickets_pp_t = None
                    cash_pp_t = None

            dk_tix_ml = matched_row.get("tickets_dk_ml")
            dk_cash_ml = matched_row.get("cash_dk_ml")
            if dk_tix_ml is not None and dk_cash_ml is not None and tickets_pp_ml is not None and cash_pp_ml is not None:
                if abs(int(tickets_pp_ml) - int(dk_tix_ml)) <= 1 and abs(int(cash_pp_ml) - int(dk_cash_ml)) <= 1:
                    tickets_pp_ml = None
                    cash_pp_ml = None
        else:
            tickets_pp = None
            cash_pp = None
            tickets_pp_ml = None
            cash_pp_ml = None
            tickets_pp_t = None
            cash_pp_t = None

        if (
            tickets_pp is None
            and cash_pp is None
            and tickets_pp_t is None
            and cash_pp_t is None
            and tickets_pp_ml is None
            and cash_pp_ml is None
            and new_date is None
        ):
            continue

        target_dict = tennis_updates_by_id if matched_row["table"] == "tennis" else data_updates_by_id
        existing = target_dict.get(matched_row["id"])
        if existing:
            merged_cash_pp = cash_pp if cash_pp is not None else existing[1]
            merged_tickets_pp = tickets_pp if tickets_pp is not None else existing[2]
            merged_cash_pp_t = cash_pp_t if cash_pp_t is not None else existing[3]
            merged_tickets_pp_t = tickets_pp_t if tickets_pp_t is not None else existing[4]
            merged_cash_pp_ml = cash_pp_ml if cash_pp_ml is not None else existing[5]
            merged_tickets_pp_ml = tickets_pp_ml if tickets_pp_ml is not None else existing[6]
            merged_new_date = new_date if new_date is not None else existing[7]
            upd_tuple = (
                matched_row["id"],
                merged_cash_pp,
                merged_tickets_pp,
                merged_cash_pp_t,
                merged_tickets_pp_t,
                merged_cash_pp_ml,
                merged_tickets_pp_ml,
                merged_new_date,
            )
        else:
            upd_tuple = (
                matched_row["id"],
                cash_pp,
                tickets_pp,
                cash_pp_t,
                tickets_pp_t,
                cash_pp_ml,
                tickets_pp_ml,
                new_date,
            )
        target_dict[matched_row["id"]] = upd_tuple

    return list(data_updates_by_id.values()), list(tennis_updates_by_id.values()), unmatched


def preload_db_games(cursor, start_date: date, end_date: date) -> tuple[dict[date, list[dict]], dict[str, list[dict]]]:
    by_date: dict[date, list[dict]] = defaultdict(list)
    by_dk_suffix: dict[str, list[dict]] = defaultdict(list)

    q_start = start_date - timedelta(days=2)
    q_end = end_date + timedelta(days=2)

    for tbl in ("data", "tennis"):
        cursor.execute(
            f"""
            SELECT id, sport, date, away_team, home_team, dk_id, start_time_confirmed, status, is_final,
                   tickets_dk, cash_dk, tickets_dk_t, cash_dk_t, tickets_dk_ml, cash_dk_ml
            FROM sports.{tbl}
            WHERE (date >= %s AND date < %s)
               OR (date >= CURRENT_DATE - INTERVAL '1 day'
                   AND date <= CURRENT_DATE + INTERVAL '7 days'
                   AND (date::time = '00:00:00' OR start_time_confirmed IS NOT TRUE)
                   AND is_final IS NOT TRUE)
            """,
            (q_start, q_end + timedelta(days=1)),
        )
        for gid, sport, dt_val, away_t, home_t, dk_id, st_conf, status_val, is_fin, t_dk, c_dk, t_dk_t, c_dk_t, t_dk_ml, c_dk_ml in cursor.fetchall():
            if not dt_val:
                continue
            gdate = dt_val.date() if isinstance(dt_val, datetime) else dt_val
            row_dict = {
                "id": gid,
                "table": tbl,
                "sport": sport or "",
                "sport_upper": (sport or "").strip().upper(),
                "date": dt_val if isinstance(dt_val, datetime) else datetime.combine(gdate, dtime(0, 0)),
                "game_date": gdate,
                "start_time_confirmed": bool(st_conf),
                "status": status_val or "",
                "is_final": bool(is_fin),
                "away_team": away_t or "",
                "home_team": home_t or "",
                "away_alnum": norm_alnum(away_t or ""),
                "home_alnum": norm_alnum(home_t or ""),
                "dk_id": dk_id,
                "tickets_dk": t_dk,
                "cash_dk": c_dk,
                "tickets_dk_t": t_dk_t,
                "cash_dk_t": c_dk_t,
                "tickets_dk_ml": t_dk_ml,
                "cash_dk_ml": c_dk_ml,
            }
            by_date[gdate].append(row_dict)
            if dk_id and not re.match(r"^\d{8}", str(dk_id)):
                m_num = re.search(r"(\d{6,})$", str(dk_id))
                if m_num:
                    by_dk_suffix[m_num.group(1)].append(row_dict)

    return by_date, by_dk_suffix


def apply_batch_updates(cursor, table_name: str, updates: list[tuple]) -> tuple[int, int]:
    if not updates:
        return 0, 0
    sql = f"""
        UPDATE sports.{table_name} AS target
        SET cash_pp = COALESCE(v.cash_pp, target.cash_pp),
            tickets_pp = COALESCE(v.tickets_pp, target.tickets_pp),
            cash_pp_t = COALESCE(v.cash_pp_t, target.cash_pp_t),
            tickets_pp_t = COALESCE(v.tickets_pp_t, target.tickets_pp_t),
            cash_pp_ml = COALESCE(v.cash_pp_ml, target.cash_pp_ml),
            tickets_pp_ml = COALESCE(v.tickets_pp_ml, target.tickets_pp_ml),
            date = CASE
                WHEN v.new_date IS NOT NULL
                     AND (target.date::time = '00:00:00' OR target.start_time_confirmed IS NOT TRUE)
                THEN v.new_date
                ELSE target.date
            END,
            start_time_confirmed = CASE
                WHEN v.new_date IS NOT NULL
                     AND (target.date::time = '00:00:00' OR target.start_time_confirmed IS NOT TRUE)
                THEN TRUE
                ELSE target.start_time_confirmed
            END,
            modified_at = CURRENT_TIMESTAMP
        FROM (VALUES %s) AS v(
            id,
            cash_pp,
            tickets_pp,
            cash_pp_t,
            tickets_pp_t,
            cash_pp_ml,
            tickets_pp_ml,
            new_date
        )
        WHERE target.id = v.id
    """
    template = "(%s::int, %s::int, %s::int, %s::int, %s::int, %s::int, %s::int, %s::timestamp)"
    try:
        psycopg2.extras.execute_values(cursor, sql, updates, template=template, page_size=500)
    except Exception as exc:
        cursor.connection.rollback()
        print(f"Warning: batch update failed for sports.{table_name} ({exc}); falling back to row-by-row...", file=sys.stderr)
        single_sql = f"""
            UPDATE sports.{table_name}
            SET cash_pp = COALESCE(%s, cash_pp),
                tickets_pp = COALESCE(%s, tickets_pp),
                cash_pp_t = COALESCE(%s, cash_pp_t),
                tickets_pp_t = COALESCE(%s, tickets_pp_t),
                cash_pp_ml = COALESCE(%s, cash_pp_ml),
                tickets_pp_ml = COALESCE(%s, tickets_pp_ml),
                date = CASE
                    WHEN %s::timestamp IS NOT NULL
                         AND (date::time = '00:00:00' OR start_time_confirmed IS NOT TRUE)
                    THEN %s::timestamp
                    ELSE date
                END,
                start_time_confirmed = CASE
                    WHEN %s::timestamp IS NOT NULL
                         AND (date::time = '00:00:00' OR start_time_confirmed IS NOT TRUE)
                    THEN TRUE
                    ELSE start_time_confirmed
                END,
                modified_at = CURRENT_TIMESTAMP
            WHERE id = %s;
        """
        fallback_sql_no_date = f"""
            UPDATE sports.{table_name}
            SET cash_pp = {_s_cash},
                tickets_pp = {_s_tix},
                cash_pp_t = {_s_cash_t},
                tickets_pp_t = {_s_tix_t},
                cash_pp_ml = {_s_cash_ml},
                tickets_pp_ml = {_s_tix_ml},
                modified_at = CURRENT_TIMESTAMP
            WHERE id = %s;
        """
        for u in updates:
            gid, c_pp, t_pp, c_pp_t, t_pp_t, c_pp_ml, t_pp_ml, n_dt = u
            try:
                cursor.execute(single_sql, (c_pp, t_pp, c_pp_t, t_pp_t, c_pp_ml, t_pp_ml, n_dt, n_dt, n_dt, gid))
            except Exception:
                cursor.connection.rollback()
                try:
                    cursor.execute(fallback_sql_no_date, (c_pp, t_pp, c_pp_t, t_pp_t, c_pp_ml, t_pp_ml, gid))
                except Exception:
                    cursor.connection.rollback()

    times_count = sum(1 for u in updates if u[7] is not None)
    return len(updates), times_count


def pack_combined_archive(cache_dir: Path) -> Path:
    archive_path = cache_dir / "playerprops_splits_all.tar.gz"
    tmp_archive = cache_dir / "playerprops_splits_all.tmp.tar.gz"
    gz_files = sorted(cache_dir.glob("playerprops_splits_*.json.gz"))
    with tarfile.open(tmp_archive, "w:gz") as tf:
        for p in gz_files:
            tf.add(str(p), arcname=p.name)
    os.replace(tmp_archive, archive_path)
    return archive_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch and backfill PlayerProps.ai betting splits into sports.data.")
    parser.add_argument("--date", type=str, help="Specific date YYYY-MM-DD to fetch and update.")
    parser.add_argument("--start-date", type=str, help="Start date YYYY-MM-DD for range backfill.")
    parser.add_argument("--end-date", type=str, help="End date YYYY-MM-DD for range backfill.")
    parser.add_argument(
        "--backfill",
        action="store_true",
        help=f"Backfill all available history from {EARLIEST_BACKFILL_DATE.isoformat()} through today + 7 days.",
    )
    parser.add_argument("--days", type=int, default=2, help="Number of days starting today to fetch in default mode (default: 2).")
    parser.add_argument("--workers", type=int, default=8, help="Concurrent HTTP download workers for backfill (default: 8).")
    parser.add_argument("--refresh-cache", action="store_true", help="Re-download from API even if .json.gz cache exists.")
    parser.add_argument("--pack-tar", action="store_true", help="Also pack all daily .json.gz files into a single tar.gz archive.")
    parser.add_argument("--dry-run", action="store_true", help="Download and match without writing to PostgreSQL.")
    args = parser.parse_args()

    today_et = datetime.now(EASTERN).date()

    if args.backfill:
        start_d = EARLIEST_BACKFILL_DATE
        end_d = today_et + timedelta(days=7)
    elif args.start_date:
        start_d = date.fromisoformat(args.start_date)
        end_d = date.fromisoformat(args.end_date) if args.end_date else today_et
    elif args.date:
        start_d = date.fromisoformat(args.date)
        end_d = start_d
    else:
        start_d = today_et
        end_d = today_et + timedelta(days=max(0, args.days - 1))

    total_days = (end_d - start_d).days + 1
    dates_to_fetch = [start_d + timedelta(days=i) for i in range(total_days)]
    print(f"[playerprops] Target range: {start_d.isoformat()} .. {end_d.isoformat()} ({total_days} day(s))")

    all_events = []
    use_cache = not args.refresh_cache

    if total_days == 1:
        payload = fetch_day_payload(dates_to_fetch[0], CACHE_DIR, use_cache=use_cache)
        evs = payload.get("events") or []
        all_events.extend(evs)
        print(f"[playerprops] {dates_to_fetch[0].isoformat()}: {len(evs)} events")
    else:
        completed = 0
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            fut_map = {
                pool.submit(fetch_day_payload, d, CACHE_DIR, use_cache): d
                for d in dates_to_fetch
            }
            for fut in as_completed(fut_map):
                d = fut_map[fut]
                completed += 1
                try:
                    payload = fut.result()
                    evs = payload.get("events") or []
                    all_events.extend(evs)
                    if completed % 50 == 0 or completed == total_days:
                        print(f"[playerprops] Downloaded/loaded {completed}/{total_days} days (total events so far: {len(all_events)})")
                except Exception as exc:
                    print(f"[playerprops] Error fetching {d.isoformat()}: {exc}", file=sys.stderr)

    if args.pack_tar:
        tar_path = pack_combined_archive(CACHE_DIR)
        print(f"[playerprops] Packed combined archive: {tar_path} ({tar_path.stat().st_size:,} bytes)")

    print(f"[playerprops] Total raw events loaded: {len(all_events)}")

    if not all_events:
        return 0

    conn = psycopg2.connect(DB_DSN)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            ensure_pp_split_columns(cur)
            translations = load_team_translations(cur)
            db_by_date, db_by_dk = preload_db_games(cur, start_d, end_d)

            data_updates, tennis_updates, unmatched = match_and_prepare_updates(
                all_events, db_by_date, db_by_dk, translations
            )
            times_data_cand = sum(1 for u in data_updates if u[7] is not None)
            times_tennis_cand = sum(1 for u in tennis_updates if u[7] is not None)
            print(
                f"[playerprops] Matched {len(data_updates)} sports.data row(s) and "
                f"{len(tennis_updates)} sports.tennis row(s) ({unmatched} non-board/unmatched events; "
                f"{times_data_cand + times_tennis_cand} with 12:00 AM placeholder times to resolve)."
            )

            if args.dry_run:
                for u in data_updates[:15]:
                    dt_info = f" new_date={u[7]}" if u[7] else ""
                    print(f"  [dry-run sports.data] id={u[0]} spread={u[2]}/{u[1]} total={u[4]}/{u[3]} ml={u[6]}/{u[5]}{dt_info}")
                return 0

            updated_data, times_data = apply_batch_updates(cur, "data", data_updates)
            updated_tennis, times_tennis = apply_batch_updates(cur, "tennis", tennis_updates)
            if (updated_data + updated_tennis) > 0:
                try:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                            source_key TEXT PRIMARY KEY,
                            last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            note TEXT
                        );
                        INSERT INTO sports.source_feed_status (source_key, last_updated_at)
                        VALUES ('pp', NOW())
                        ON CONFLICT (source_key) DO UPDATE SET last_updated_at = NOW();
                        """
                    )
                except Exception as hb_exc:
                    print(f"[playerprops] Warning updating source_feed_status: {hb_exc}")
            print(
                f"[playerprops] Successfully updated {updated_data} row(s) in sports.data and {updated_tennis} row(s) in sports.tennis "
                f"({times_data + times_tennis} start times confirmed/resolved from 12:00 AM)."
            )
    finally:
        conn.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
