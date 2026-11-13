#!/usr/bin/env python3
"""
pikkit_props_store.py

Shared parser and PostgreSQL storage module for Pikkit pre-game player prop
ticket breakdowns (`popular_prop_markets["odds"]` and pre-game `popular_picks`).

Guarantees strict T-0 pre-game freeze: rows captured pre-game (`is_pregame = TRUE`)
are never overwritten by live/post-game `popular_picks` snapshots.
"""

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from psycopg2.extras import execute_values

PREGAME_STATUSES = {"not_started", "notstarted", "open", "scheduled", "pre_match", ""}

SPORT_MAP = {
    "NBA": "NBA",
    "WNBA": "WNBA",
    "NCAAM": "CBB",
    "NCAAB": "CBB",
    "CBB": "CBB",
    "NHL": "NHL",
    "NFL": "NFL",
    "NCAAFB": "CFB",
    "NCAAF": "CFB",
    "CFB": "CFB",
    "MLB": "MLB",
    "UFC": "UFC",
    "MMA": "UFC",
    "ATP": "TEN",
    "WTA": "TEN",
    "TEN": "TEN",
    "TENNIS": "TEN",
    "MLS": "SOC",
    "EPL": "SOC",
    "LALIGA": "SOC",
    "SERIEA": "SOC",
    "BUNDESLIGA": "SOC",
    "LIGUE1": "SOC",
    "UCL": "SOC",
    "UEL": "SOC",
}

# Ordered longest-suffix-first so multi-word suffixes match cleanly before single words
STAT_SUFFIX_MAP: List[Tuple[str, str]] = [
    # Basketball
    ("_points_rebounds_assists", "pts_reb_ast"),
    ("_points_rebounds", "pts_reb"),
    ("_points_assists", "pts_ast"),
    ("_rebounds_assists", "reb_ast"),
    ("_steals_blocks", "stl_blk"),
    ("_made_threes", "threes"),
    ("_three_pointers", "threes"),
    ("_threes_made", "threes"),
    ("_3_pointers", "threes"),
    ("_double_double", "double_double"),
    ("_triple_double", "triple_double"),
    ("_turnovers", "turnovers"),
    ("_rebounds", "rebounds"),
    ("_assists", "assists"),
    ("_steals", "steals"),
    ("_blocks", "blocks"),
    # Football
    ("_rushing_receiving_yards", "rush_rec_yards"),
    ("_rush_rec_yards", "rush_rec_yards"),
    ("_passing_completions", "pass_completions"),
    ("_passing_completion", "pass_completions"),
    ("_passing_attempts", "pass_attempts"),
    ("_rushing_attempts", "rush_attempts"),
    ("_receiving_yards", "receiving_yards"),
    ("_rushing_yards", "rushing_yards"),
    ("_passing_yards", "passing_yards"),
    ("_passing_tds", "pass_tds"),
    ("_pass_tds", "pass_tds"),
    ("_interceptions", "interceptions"),
    ("_longest_reception", "longest_rec"),
    ("_longest_rush", "longest_rush"),
    ("_receptions", "receptions"),
    ("_touchdowns", "touchdowns"),
    ("_kicking_points", "kicking_points"),
    ("_fg_made", "fg_made"),
    # Hockey
    ("_shots_on_goal", "shots"),
    ("_blocked_shots", "blocked_shots"),
    ("_power_play_points", "pp_points"),
    ("_saves", "saves"),
    ("_goals", "goals"),
    ("_shots", "shots"),
    # Baseball
    ("_hits_runs_rbi", "hits_runs_rbi"),
    ("_hits_runs_rbis", "hits_runs_rbi"),
    ("_runs_rbi", "runs_rbi"),
    ("_pitcher_strikeouts", "pitcher_strikeouts"),
    ("_pitching_strikeouts", "pitcher_strikeouts"),
    ("_batting_strikeouts", "batter_strikeouts"),
    ("_pitching_outs", "pitching_outs"),
    ("_outs_recorded", "pitching_outs"),
    ("_hits_allowed", "hits_allowed"),
    ("_earned_runs", "earned_runs"),
    ("_batting_walks", "batter_walks"),
    ("_walks_allowed", "pitcher_walks"),
    ("_stolen_bases", "stolen_bases"),
    ("_total_bases", "total_bases"),
    ("_homeruns", "home_runs"),
    ("_home_runs", "home_runs"),
    ("_strikeouts", "strikeouts"),
    ("_bases", "total_bases"),
    ("_hits", "hits"),
    ("_runs", "runs"),
    ("_rbis", "rbis"),
    ("_rbi", "rbis"),
    # Shared (Points comes after multi-word suffixes)
    ("_points", "points"),
]

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS sports.pikkit_prop_markets (
    id SERIAL PRIMARY KEY,
    pk_event_id VARCHAR(48) NOT NULL,
    sports_data_id INTEGER,
    sport VARCHAR(16),
    league_raw VARCHAR(32),
    game_date TIMESTAMP WITHOUT TIME ZONE,
    away_team TEXT,
    home_team TEXT,
    captured_status VARCHAR(32),
    is_pregame BOOLEAN NOT NULL DEFAULT TRUE,
    source_type VARCHAR(24) NOT NULL DEFAULT 'prop_market',
    market_key TEXT NOT NULL,
    market_display TEXT,
    player_id VARCHAR(64),
    player_name TEXT,
    stat_type VARCHAR(48),
    line_value DOUBLE PRECISION NOT NULL,
    over_odds_dec DOUBLE PRECISION,
    under_odds_dec DOUBLE PRECISION,
    over_odds_am INTEGER,
    under_odds_am INTEGER,
    market_total_picks INTEGER,
    over_picks INTEGER,
    under_picks INTEGER,
    paired_picks INTEGER,
    over_pick_pct DOUBLE PRECISION,
    pop_pick_side VARCHAR(16),
    pop_pick_count INTEGER,
    pop_pick_odds_dec DOUBLE PRECISION,
    actual_stat DOUBLE PRECISION,
    over_outcome SMALLINT,
    graded_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (pk_event_id, market_key, line_value)
);
CREATE INDEX IF NOT EXISTS idx_pikkit_prop_markets_sd_id ON sports.pikkit_prop_markets (sports_data_id);
CREATE INDEX IF NOT EXISTS idx_pikkit_prop_markets_sport_date ON sports.pikkit_prop_markets (sport, game_date);
CREATE INDEX IF NOT EXISTS idx_pikkit_prop_markets_player ON sports.pikkit_prop_markets (sport, player_name);
"""


def ensure_pikkit_prop_table(cur) -> None:
    cur.execute(CREATE_TABLE_SQL)


def decimal_to_american(dec: Any) -> Optional[int]:
    if dec is None:
        return None
    try:
        f = float(dec)
        if f <= 1.0001 or f > 250.0:
            return None
        if f >= 2.0:
            return int(round((f - 1.0) * 100.0))
        return int(round(-100.0 / (f - 1.0)))
    except (ValueError, TypeError, ZeroDivisionError):
        return None


def parse_player_and_stat(market_key: str, market_display: str, sport: str = "") -> Tuple[str, str]:
    """Extracts canonical (player_name, stat_type) from Pikkit's market_key and display_name."""
    mk = (market_key or "").strip().lower()
    disp = (market_display or "").strip()

    # Strip period qualifiers like _1q, _1h, _1p so we don't confuse period props with full-game props
    for period_suf in ("_1q", "_2q", "_3q", "_4q", "_1h", "_2h", "_1p", "_2p", "_3p", "_f5", "_1st_inning"):
        if mk.endswith(period_suf):
            return disp, f"period{period_suf}"

    matched_stat = None
    slug_prefix = mk
    for suf, canon in STAT_SUFFIX_MAP:
        if mk.endswith(suf) and len(mk) > len(suf):
            matched_stat = canon
            slug_prefix = mk[: -len(suf)]
            break

    # Refine MLB strikeouts (pitcher vs batter when generic _strikeouts)
    if matched_stat == "strikeouts" and sport.upper() == "MLB":
        if "batter" in mk or "batting" in mk or "hitter" in disp.lower():
            matched_stat = "batter_strikeouts"
        else:
            matched_stat = "pitcher_strikeouts"

    # Extract clean human-readable player_name from display_name if possible
    player_name = ""
    if disp:
        # Remove trailing stat words from display_name by matching word count of slug_prefix
        disp_clean = re.sub(r"\s*\([^)]*\)\s*$", "", disp).strip()
        slug_tokens = [t for t in slug_prefix.split("_") if t]
        disp_tokens = disp_clean.split()
        if slug_tokens and len(disp_tokens) > len(slug_tokens):
            # Walk tokens matching player name prefix
            candidate = " ".join(disp_tokens[: len(slug_tokens)])
            player_name = candidate
        if not player_name:
            # Fallback: strip known display stat endings
            player_name = re.sub(
                r"\s+(PRA|Pts\s*\+\s*Reb\s*\+\s*Ast|Points|Rebounds|Assists|Made Threes|3-Pointers|Steals|Blocks|"
                r"Turnovers|Shots on Goal|Shots|Goals|Saves|Blocked Shots|Rec\.\s*Yards|Receiving Yards|"
                r"Rush\s*Yards|Rushing Yards|Pass\s*Yards|Passing Yards|Pass\s*TDs|Passing TDs|Pass\s*Comp\.|"
                r"Pass\s*Att\.|Rush\s*Att\.|Receptions|TDs|Anytime TD Scorer|Home Runs|Hits\s*\+\s*Runs\s*\+\s*RBI|"
                r"Total Bases|Bases|Stolen Bases|Hits Allowed|Earned Runs|Strikeouts|Walks|Hits|Runs|RBIs?)$",
                "",
                disp_clean,
                flags=re.IGNORECASE,
            ).strip()
    if not player_name and slug_prefix:
        player_name = " ".join(w.capitalize() for w in slug_prefix.split("_") if w)

    return player_name, (matched_stat or "other")


def _slugify_market_name(market_name: str) -> str:
    s = re.sub(r"\([^)]*\)", "", market_name or "").strip().lower()
    s = s.replace("rec. yards", "receiving_yards").replace("rush yards", "rushing_yards")
    s = s.replace("pass yards", "passing_yards").replace("pass tds", "passing_tds")
    s = s.replace("made threes", "made_threes").replace("hits + runs + rbi", "hits_runs_rbi")
    s = s.replace("pra", "points_rebounds_assists")
    s = re.sub(r"[^a-z0-9.]+", "_", s).strip("_")
    return s


def extract_pikkit_props_from_event(
    event_data: Dict[str, Any],
    sports_data_id: Optional[int] = None,
    sport_override: Optional[str] = None,
    game_date_override: Optional[datetime] = None,
    away_override: Optional[str] = None,
    home_override: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Extracts normalized prop market records from a Pikkit `/event/foryou/{id}` dict.
    Supports `_pregame_snapshot` if preserved by `pikkit_cache.save_cached_response`.
    """
    if not isinstance(event_data, dict):
        return []

    info = event_data.get("info") or {}
    pk_event_id = str(info.get("_id") or "").strip()
    if not pk_event_id:
        return []

    raw_status = str(info.get("status") or "").strip().lower()
    pregame_snap = event_data.get("_pregame_snapshot") if isinstance(event_data.get("_pregame_snapshot"), dict) else None
    is_live_or_closed = raw_status not in PREGAME_STATUSES

    ev_info = info.get("event_info") or {}
    league_raw = str(((ev_info.get("league") or {}).get("short") or "")).strip().upper()
    sport = (sport_override or SPORT_MAP.get(league_raw) or league_raw or "")[:16].upper()

    away_team = away_override or ((ev_info.get("away") or {}).get("full") or "")
    home_team = home_override or ((ev_info.get("home") or {}).get("full") or "")

    game_date = game_date_override
    if game_date is None and info.get("start_time"):
        try:
            dt_utc = datetime.fromisoformat(str(info["start_time"]).replace("Z", "+00:00"))
            game_date = dt_utc.astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None)
        except Exception:
            game_date = None

    # Prefer pre-game prop markets (either live pre-game payload or preserved _pregame_snapshot)
    ppm = event_data.get("popular_prop_markets")
    ppm_is_pregame = not is_live_or_closed
    captured_status = raw_status or "not_started"
    if not (isinstance(ppm, dict) and ppm.get("odds")) and pregame_snap:
        snap_ppm = pregame_snap.get("popular_prop_markets")
        if isinstance(snap_ppm, dict) and snap_ppm.get("odds"):
            ppm = snap_ppm
            ppm_is_pregame = True
            captured_status = str(pregame_snap.get("status") or "not_started")
    elif isinstance(ppm, dict) and ppm.get("odds"):
        # Pikkit ONLY populates popular_prop_markets pre-game, so if present it is pre-game
        ppm_is_pregame = True
        if is_live_or_closed:
            captured_status = "not_started_preserved"

    records_by_key: Dict[Tuple[str, float], Dict[str, Any]] = {}

    if isinstance(ppm, dict) and isinstance(ppm.get("odds"), list):
        for m in ppm["odds"]:
            if not isinstance(m, dict):
                continue
            cats = m.get("categories") or []
            if "player_prop" not in cats and not m.get("player_id"):
                continue
            market_key = str(m.get("name") or "").strip().lower()
            market_display = str(m.get("display_name") or "").strip()
            if not market_key:
                continue

            player_name, stat_type = parse_player_and_stat(market_key, market_display, sport=sport)
            if stat_type.startswith("period_"):
                continue

            market_total_picks = int(m.get("num_picks") or 0)
            player_id = str(m.get("player_id") or "")[:64] or None

            for out_grp in (m.get("outcomes") or []):
                if not isinstance(out_grp, dict):
                    continue
                raw_val = out_grp.get("value")
                if raw_val is None:
                    # Yes/No touchdown / goalscorer market -> line 0.5
                    if stat_type in ("touchdowns", "goals", "double_double", "triple_double"):
                        line_val = 0.5
                    else:
                        continue
                else:
                    try:
                        line_val = float(raw_val)
                    except (ValueError, TypeError):
                        continue

                over_picks = None
                under_picks = None
                over_dec = None
                under_dec = None

                for oc in (out_grp.get("outcomes") or []):
                    if not isinstance(oc, dict):
                        continue
                    oname = str(oc.get("name") or "").strip().lower()
                    opicks = int(oc.get("num_picks") or 0) if oc.get("num_picks") is not None else 0
                    oodds = None
                    try:
                        if oc.get("odds") is not None:
                            oodds = float(oc.get("odds"))
                    except (ValueError, TypeError):
                        oodds = None

                    if oname in ("over", "yes"):
                        over_picks = opicks
                        over_dec = oodds
                    elif oname in ("under", "no"):
                        under_picks = opicks
                        under_dec = oodds

                if over_picks is None and under_picks is None:
                    continue

                o_cnt = over_picks or 0
                u_cnt = under_picks or 0
                paired = o_cnt + u_cnt
                over_pct = round(100.0 * o_cnt / paired, 2) if paired > 0 else None

                rec_key = (market_key, line_val)
                records_by_key[rec_key] = {
                    "pk_event_id": pk_event_id,
                    "sports_data_id": sports_data_id,
                    "sport": sport,
                    "league_raw": league_raw[:32] if league_raw else None,
                    "game_date": game_date,
                    "away_team": away_team,
                    "home_team": home_team,
                    "captured_status": captured_status[:32],
                    "is_pregame": bool(ppm_is_pregame),
                    "source_type": "prop_market",
                    "market_key": market_key,
                    "market_display": market_display,
                    "player_id": player_id,
                    "player_name": player_name,
                    "stat_type": stat_type[:48],
                    "line_value": line_val,
                    "over_odds_dec": over_dec,
                    "under_odds_dec": under_dec,
                    "over_odds_am": decimal_to_american(over_dec),
                    "under_odds_am": decimal_to_american(under_dec),
                    "market_total_picks": market_total_picks,
                    "over_picks": o_cnt,
                    "under_picks": u_cnt,
                    "paired_picks": paired,
                    "over_pick_pct": over_pct,
                    "pop_pick_side": None,
                    "pop_pick_count": None,
                    "pop_pick_odds_dec": None,
                }

    # Enrich/capture popular_picks (preferring pregame snapshot if available)
    pop_list = None
    pop_is_pregame = not is_live_or_closed
    if not is_live_or_closed and isinstance(event_data.get("popular_picks"), list):
        pop_list = event_data.get("popular_picks")
        pop_is_pregame = True
    elif pregame_snap and isinstance(pregame_snap.get("popular_picks"), list):
        pop_list = pregame_snap.get("popular_picks")
        pop_is_pregame = True
    elif isinstance(event_data.get("popular_picks"), list):
        pop_list = event_data.get("popular_picks")
        pop_is_pregame = False

    if isinstance(pop_list, list):
        for pp in pop_list:
            if not isinstance(pp, dict):
                continue
            mname = str(pp.get("market_name") or "").strip()
            if not mname or mname.lower() in ("moneyline", "spread", "total", "run line", "puck line"):
                continue
            side = str(pp.get("name") or "").strip().lower()
            raw_val = pp.get("value")
            if raw_val is None:
                if "td scorer" in mname.lower() or "goalscorer" in mname.lower():
                    line_val = 0.5
                    player_disp = str(pp.get("short_display_name") or "").strip()
                    if not player_disp:
                        continue
                    m_display = f"{player_disp} TDs" if "td" in mname.lower() else f"{player_disp} Goals"
                    m_key = _slugify_market_name(player_disp) + ("_touchdowns" if "td" in mname.lower() else "_goals")
                    side = "over"
                else:
                    continue
            else:
                try:
                    line_val = float(raw_val)
                except (ValueError, TypeError):
                    continue
                if side not in ("over", "under"):
                    continue
                m_display = mname
                m_key = _slugify_market_name(mname)

            if not m_key:
                continue

            pp_count = int(pp.get("num_picks") or 0)
            pp_odds = None
            try:
                if pp.get("odds") is not None:
                    pp_odds = float(pp.get("odds"))
            except (ValueError, TypeError):
                pp_odds = None

            rec_key = (m_key, line_val)
            if rec_key in records_by_key:
                # Enrich existing prop_market record ONLY if pop_list is pregame or pop_pick_count is empty
                existing = records_by_key[rec_key]
                if pop_is_pregame or existing["pop_pick_count"] is None:
                    existing["pop_pick_side"] = side[:16]
                    existing["pop_pick_count"] = pp_count
                    existing["pop_pick_odds_dec"] = pp_odds
            else:
                player_name, stat_type = parse_player_and_stat(m_key, m_display, sport=sport)
                if stat_type.startswith("period_"):
                    continue
                records_by_key[rec_key] = {
                    "pk_event_id": pk_event_id,
                    "sports_data_id": sports_data_id,
                    "sport": sport,
                    "league_raw": league_raw[:32] if league_raw else None,
                    "game_date": game_date,
                    "away_team": away_team,
                    "home_team": home_team,
                    "captured_status": ("not_started" if pop_is_pregame else raw_status)[:32],
                    "is_pregame": bool(pop_is_pregame),
                    "source_type": "popular_pick",
                    "market_key": m_key,
                    "market_display": m_display,
                    "player_id": None,
                    "player_name": player_name,
                    "stat_type": stat_type[:48],
                    "line_value": line_val,
                    "over_odds_dec": pp_odds if side == "over" and pop_is_pregame else None,
                    "under_odds_dec": pp_odds if side == "under" and pop_is_pregame else None,
                    "over_odds_am": decimal_to_american(pp_odds) if side == "over" and pop_is_pregame else None,
                    "under_odds_am": decimal_to_american(pp_odds) if side == "under" and pop_is_pregame else None,
                    "market_total_picks": pp_count,
                    "over_picks": pp_count if side == "over" else None,
                    "under_picks": pp_count if side == "under" else None,
                    "paired_picks": None,
                    "over_pick_pct": None,
                    "pop_pick_side": side[:16],
                    "pop_pick_count": pp_count,
                    "pop_pick_odds_dec": pp_odds,
                }

    return list(records_by_key.values())


UPSERT_PROPS_BATCH_SQL = """
INSERT INTO sports.pikkit_prop_markets (
    pk_event_id, sports_data_id, sport, league_raw, game_date, away_team, home_team,
    captured_status, is_pregame, source_type, market_key, market_display, player_id,
    player_name, stat_type, line_value, over_odds_dec, under_odds_dec, over_odds_am,
    under_odds_am, market_total_picks, over_picks, under_picks, paired_picks,
    over_pick_pct, pop_pick_side, pop_pick_count, pop_pick_odds_dec, updated_at
) VALUES %s
ON CONFLICT (pk_event_id, market_key, line_value) DO UPDATE SET
    sports_data_id = COALESCE(EXCLUDED.sports_data_id, sports.pikkit_prop_markets.sports_data_id),
    sport = COALESCE(NULLIF(EXCLUDED.sport, ''), sports.pikkit_prop_markets.sport),
    league_raw = COALESCE(EXCLUDED.league_raw, sports.pikkit_prop_markets.league_raw),
    game_date = COALESCE(EXCLUDED.game_date, sports.pikkit_prop_markets.game_date),
    away_team = COALESCE(NULLIF(EXCLUDED.away_team, ''), sports.pikkit_prop_markets.away_team),
    home_team = COALESCE(NULLIF(EXCLUDED.home_team, ''), sports.pikkit_prop_markets.home_team),
    -- STRICT T-0 FREEZE: Never overwrite pre-game prop market splits with post-game snapshots
    captured_status = CASE
        WHEN sports.pikkit_prop_markets.is_pregame IS TRUE AND EXCLUDED.is_pregame IS NOT TRUE
        THEN sports.pikkit_prop_markets.captured_status
        ELSE EXCLUDED.captured_status
    END,
    is_pregame = (sports.pikkit_prop_markets.is_pregame IS TRUE OR EXCLUDED.is_pregame IS TRUE),
    source_type = CASE
        WHEN sports.pikkit_prop_markets.source_type = 'prop_market' OR EXCLUDED.source_type = 'prop_market'
        THEN 'prop_market'
        ELSE EXCLUDED.source_type
    END,
    market_display = COALESCE(NULLIF(EXCLUDED.market_display, ''), sports.pikkit_prop_markets.market_display),
    player_id = COALESCE(EXCLUDED.player_id, sports.pikkit_prop_markets.player_id),
    player_name = COALESCE(NULLIF(EXCLUDED.player_name, ''), sports.pikkit_prop_markets.player_name),
    stat_type = CASE
        WHEN EXCLUDED.stat_type IS NOT NULL AND EXCLUDED.stat_type <> 'other' THEN EXCLUDED.stat_type
        ELSE COALESCE(sports.pikkit_prop_markets.stat_type, EXCLUDED.stat_type)
    END,
    over_odds_dec = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.over_odds_dec IS NOT NULL THEN EXCLUDED.over_odds_dec
        ELSE COALESCE(sports.pikkit_prop_markets.over_odds_dec, EXCLUDED.over_odds_dec)
    END,
    under_odds_dec = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.under_odds_dec IS NOT NULL THEN EXCLUDED.under_odds_dec
        ELSE COALESCE(sports.pikkit_prop_markets.under_odds_dec, EXCLUDED.under_odds_dec)
    END,
    over_odds_am = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.over_odds_am IS NOT NULL THEN EXCLUDED.over_odds_am
        ELSE COALESCE(sports.pikkit_prop_markets.over_odds_am, EXCLUDED.over_odds_am)
    END,
    under_odds_am = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.under_odds_am IS NOT NULL THEN EXCLUDED.under_odds_am
        ELSE COALESCE(sports.pikkit_prop_markets.under_odds_am, EXCLUDED.under_odds_am)
    END,
    market_total_picks = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.source_type = 'prop_market' THEN EXCLUDED.market_total_picks
        WHEN sports.pikkit_prop_markets.is_pregame IS TRUE THEN sports.pikkit_prop_markets.market_total_picks
        ELSE COALESCE(EXCLUDED.market_total_picks, sports.pikkit_prop_markets.market_total_picks)
    END,
    over_picks = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.source_type = 'prop_market' THEN EXCLUDED.over_picks
        WHEN sports.pikkit_prop_markets.is_pregame IS TRUE THEN sports.pikkit_prop_markets.over_picks
        ELSE COALESCE(EXCLUDED.over_picks, sports.pikkit_prop_markets.over_picks)
    END,
    under_picks = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.source_type = 'prop_market' THEN EXCLUDED.under_picks
        WHEN sports.pikkit_prop_markets.is_pregame IS TRUE THEN sports.pikkit_prop_markets.under_picks
        ELSE COALESCE(EXCLUDED.under_picks, sports.pikkit_prop_markets.under_picks)
    END,
    paired_picks = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.source_type = 'prop_market' THEN EXCLUDED.paired_picks
        WHEN sports.pikkit_prop_markets.is_pregame IS TRUE THEN sports.pikkit_prop_markets.paired_picks
        ELSE COALESCE(EXCLUDED.paired_picks, sports.pikkit_prop_markets.paired_picks)
    END,
    over_pick_pct = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.source_type = 'prop_market' THEN EXCLUDED.over_pick_pct
        WHEN sports.pikkit_prop_markets.is_pregame IS TRUE THEN sports.pikkit_prop_markets.over_pick_pct
        ELSE COALESCE(EXCLUDED.over_pick_pct, sports.pikkit_prop_markets.over_pick_pct)
    END,
    pop_pick_side = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.pop_pick_side IS NOT NULL THEN EXCLUDED.pop_pick_side
        ELSE COALESCE(sports.pikkit_prop_markets.pop_pick_side, EXCLUDED.pop_pick_side)
    END,
    pop_pick_count = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.pop_pick_count IS NOT NULL THEN EXCLUDED.pop_pick_count
        ELSE COALESCE(sports.pikkit_prop_markets.pop_pick_count, EXCLUDED.pop_pick_count)
    END,
    pop_pick_odds_dec = CASE
        WHEN EXCLUDED.is_pregame IS TRUE AND EXCLUDED.pop_pick_odds_dec IS NOT NULL THEN EXCLUDED.pop_pick_odds_dec
        ELSE COALESCE(sports.pikkit_prop_markets.pop_pick_odds_dec, EXCLUDED.pop_pick_odds_dec)
    END,
    updated_at = NOW();
"""

_TABLE_READY = False


def upsert_pikkit_records_batch(cur, records: List[Dict[str, Any]], ensure_table: bool = True) -> int:
    global _TABLE_READY
    if not records:
        return 0
    if ensure_table and not _TABLE_READY:
        ensure_pikkit_prop_table(cur)
        _TABLE_READY = True

    cols = (
        "pk_event_id", "sports_data_id", "sport", "league_raw", "game_date", "away_team", "home_team",
        "captured_status", "is_pregame", "source_type", "market_key", "market_display", "player_id",
        "player_name", "stat_type", "line_value", "over_odds_dec", "under_odds_dec", "over_odds_am",
        "under_odds_am", "market_total_picks", "over_picks", "under_picks", "paired_picks",
        "over_pick_pct", "pop_pick_side", "pop_pick_count", "pop_pick_odds_dec",
    )
    rows = [tuple(r.get(c) for c in cols) for r in records]
    template = "(" + ", ".join(["%s"] * len(cols)) + ", NOW())"
    execute_values(cur, UPSERT_PROPS_BATCH_SQL, rows, template=template, page_size=500)
    return len(rows)


def upsert_pikkit_event_props(
    cur,
    event_data: Dict[str, Any],
    sports_data_id: Optional[int] = None,
    sport: Optional[str] = None,
    game_date: Optional[datetime] = None,
    away_team: Optional[str] = None,
    home_team: Optional[str] = None,
) -> int:
    """Extracts and upserts all prop markets from a single Pikkit event dict."""
    records = extract_pikkit_props_from_event(
        event_data,
        sports_data_id=sports_data_id,
        sport_override=sport,
        game_date_override=game_date,
        away_override=away_team,
        home_override=home_team,
    )
    if not records:
        return 0
    return upsert_pikkit_records_batch(cur, records)
