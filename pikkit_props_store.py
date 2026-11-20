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
    for stmt in (
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS under_pick_pct DOUBLE PRECISION",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS crowd_diff_pct DOUBLE PRECISION",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS dk_line DOUBLE PRECISION",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS dk_over_odds_am INTEGER",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS dk_under_odds_am INTEGER",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS fd_line DOUBLE PRECISION",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS fd_over_odds_am INTEGER",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS fd_under_odds_am INTEGER",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS dk_line_diff DOUBLE PRECISION",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS dk_edge_pct DOUBLE PRECISION",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS linked_mid INTEGER",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS score_openai REAL",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS score_claude REAL",
        "ALTER TABLE sports.pikkit_prop_markets ADD COLUMN IF NOT EXISTS score_50_50 REAL",
    ):
        cur.execute(stmt)


def ensure_temp_picks_prop_columns(cur) -> None:
    """Ensures persistent Pikkit prop telemetry, DK prop differential, and 50/50 OAI+Claude columns exist on temp.picks."""
    for stmt in (
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop_source TEXT",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS player_name TEXT",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop_stat_type TEXT",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop_direction VARCHAR(12)",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop_line DOUBLE PRECISION",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_prop_market_id INTEGER",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_prop_line DOUBLE PRECISION",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_over_picks INTEGER",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_under_picks INTEGER",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_total_picks INTEGER",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_over_pct DOUBLE PRECISION",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_under_pct DOUBLE PRECISION",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_crowd_delta DOUBLE PRECISION",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_over_odds INTEGER",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pk_under_odds INTEGER",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS dk_prop_line DOUBLE PRECISION",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS dk_prop_odds INTEGER",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS dk_consensus_line DOUBLE PRECISION",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS dk_line_diff DOUBLE PRECISION",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS dk_edge_pct DOUBLE PRECISION",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_50_50 REAL",
    ):
        cur.execute(stmt)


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

    from kickoff_cutoff import is_kicked_off_py
    is_live_or_closed = is_kicked_off_py(
        game_date,
        status=raw_status,
        is_final=(raw_status in ("closed", "final", "finished", "completed", "ended")),
        grace_minutes=15,
    )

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
    cur.execute(
        """
        UPDATE sports.pikkit_prop_markets
        SET under_pick_pct = ROUND((100.0 - over_pick_pct)::numeric, 2),
            crowd_diff_pct = ROUND((2.0 * over_pick_pct - 100.0)::numeric, 2)
        WHERE over_pick_pct IS NOT NULL
          AND (under_pick_pct IS NULL OR crowd_diff_pct IS NULL);
        """
    )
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


PICK_TEXT_STAT_ALIASES: List[Tuple[str, str]] = [
    ("pts + reb + ast", "pts_reb_ast"),
    ("points + rebounds + assists", "pts_reb_ast"),
    ("pra", "pts_reb_ast"),
    ("pts + reb", "pts_reb"),
    ("points + rebounds", "pts_reb"),
    ("pts + ast", "pts_ast"),
    ("points + assists", "pts_ast"),
    ("reb + ast", "reb_ast"),
    ("rebounds + assists", "reb_ast"),
    ("rushing + receiving yards", "rush_rec_yards"),
    ("rush + rec yards", "rush_rec_yards"),
    ("passing completions", "pass_completions"),
    ("completions", "pass_completions"),
    ("passing attempts", "pass_attempts"),
    ("pass attempts", "pass_attempts"),
    ("rushing attempts", "rush_attempts"),
    ("rush attempts", "rush_attempts"),
    ("carries", "rush_attempts"),
    ("receiving yards", "receiving_yards"),
    ("rec yards", "receiving_yards"),
    ("rushing yards", "rushing_yards"),
    ("rush yards", "rushing_yards"),
    ("passing+rushing", "pass_rush_yards"),
    ("pass+rush", "pass_rush_yards"),
    ("rushing+receiving", "rush_rec_yards"),
    ("rush+rec", "rush_rec_yards"),
    ("passing yards", "passing_yards"),
    ("pass yards", "passing_yards"),
    ("passing tds", "pass_tds"),
    ("pass tds", "pass_tds"),
    ("interceptions", "interceptions"),
    ("receptions", "receptions"),
    ("catches", "receptions"),
    ("shots on goal", "shots"),
    ("sog", "shots"),
    ("blocked shots", "blocked_shots"),
    ("saves", "saves"),
    ("hits + runs + rbis", "hits_runs_rbi"),
    ("hits + runs + rbi", "hits_runs_rbi"),
    ("h+r+rbi", "hits_runs_rbi"),
    ("outs recorded", "pitching_outs"),
    ("pitching outs", "pitching_outs"),
    ("total bases", "total_bases"),
    ("earned runs", "earned_runs"),
    ("hits allowed", "hits_allowed"),
    ("stolen bases", "stolen_bases"),
    ("home runs", "home_runs"),
    ("strikeouts", "strikeouts"),
    ("3-pointers", "threes"),
    ("3-pt", "threes"),
    ("made threes", "threes"),
    ("threes", "threes"),
    ("rebounds", "rebounds"),
    ("assists", "assists"),
    ("steals", "steals"),
    ("blocks", "blocks"),
    ("turnovers", "turnovers"),
    ("points", "points"),
    ("shots", "shots"),
    ("goals", "goals"),
    ("hits", "hits"),
    ("runs", "runs"),
    ("rbis", "rbis"),
    ("rbi", "rbis"),
]


def _norm_alpha(s: str) -> str:
    s_clean = re.sub(r"\b(jr|sr|ii|iii|iv)\b", "", (s or "").lower())
    return re.sub(r"[^a-z]+", " ", s_clean).strip()


def compute_50_50_prop_score(
    score_openai: Optional[float],
    score_claude: Optional[float],
) -> Optional[float]:
    """Computes the empirically validated 0.50 * OpenAI + 0.50 * Claude prop AI composite."""
    oai = float(score_openai) if score_openai is not None and float(score_openai) >= 0.0 else None
    cld = float(score_claude) if score_claude is not None and float(score_claude) >= 0.0 else None
    if oai is not None and cld is not None:
        return round(0.50 * oai + 0.50 * cld, 2)
    if oai is not None:
        return round(oai, 2)
    if cld is not None:
        return round(cld, 2)
    return None


def classify_prop_source(expert_name: str, pick_text: str = "", existing_source: str = "") -> str:
    exp = (expert_name or "").strip().lower()
    pt = (pick_text or "").strip().lower()
    ex = (existing_source or "").strip().lower()
    if ex in ("dk_diff", "chao", "jd", "pikkit_fade", "user_ai", "nhl_niche", "nba_live"):
        return ex
    if "user" in exp or "write-up" in exp or "writeup" in exp or "ai check" in exp:
        return "user_ai"
    if "drchao" in exp or "chao" in exp or "sic" in exp:
        return "chao"
    if exp in ("dk differential", "dk high-diff", "dk prop split", "dk crowd fade") or "[dk " in pt:
        return "dk_diff"
    if "bolt" in exp or "*bolt*" in pt:
        return "dk_diff"
    if "jonathan davis" in exp or exp == "jd" or "jake han" in exp or "inter-period" in exp:
        return "jd"
    if "pikkit" in exp or "goldmine" in exp:
        return "pikkit_fade"
    return "vsin"


def parse_pick_text_prop_details(pick_text: str, sport: str = "") -> Dict[str, Any]:
    """
    Extracts structured prop fields from VSiN, DrChao, JD, BOLT, or DK Differential pick_text:
      - player_name, stat_type, direction ('OVER'/'UNDER'/'YES'), line_value, odds_am, bolt_edge_pct, is_player_prop
    """
    raw = (pick_text or "").strip()
    clean = re.sub(r"\[(.*?)\]\(/propicks/game/\?[^)]+\)", r"\1", raw)
    clean = re.sub(r"\(/propicks/game/\?[^)]+\)", "", clean).strip()
    clean = clean.lstrip("[")

    bolt_edge_pct: Optional[float] = None
    m_bolt = re.search(r"\*?(?:BOLT|JOLT)\*?\s*([\d.]+)%\s*Edge\s*", clean, flags=re.IGNORECASE)
    if m_bolt:
        try:
            bolt_edge_pct = float(m_bolt.group(1))
        except ValueError:
            bolt_edge_pct = None
        clean = clean[m_bolt.end():].strip()

    # Strip leading "TeamA at TeamB " prefix when followed by Player Name (Team) OVER/UNDER
    clean = re.sub(
        r"^[A-Za-z0-9 .'\-]+?\s+(?:at|vs\.?|@)\s+[A-Za-z0-9 .'\-]+?\s+(?=[A-Z][a-zA-Z.'\-]+\s+[A-Z])",
        "",
        clean,
    ).strip()

    direction = "YES"
    line_val: Optional[float] = None
    m_dir = re.search(r"\b(OVER|UNDER)\s*\(?\s*(\d+(?:\.\d+)?)\s*\)?", clean, flags=re.IGNORECASE)
    if not m_dir:
        m_dir = re.search(r"\b([OU])(\d+(?:\.\d+)?)\b", clean)
    if m_dir:
        d_tok = m_dir.group(1).upper()
        direction = "OVER" if d_tok in ("OVER", "O") else "UNDER"
        try:
            line_val = float(m_dir.group(2))
        except ValueError:
            line_val = None

    odds_am: Optional[int] = None
    for m_od in re.finditer(r"\(\s*([+-]\d{3,4})\s*\)|(?<!\d)([+-]\d{3,4})\b", clean):
        cand = m_od.group(1) or m_od.group(2)
        if cand:
            try:
                odds_am = int(cand)
            except ValueError:
                pass

    # Extract stat_type from bracketed [ Stat ] or trailing words
    stat_type = "other"
    low_clean = clean.lower()
    m_br = re.search(r"\[\s*([^\]]+?)\s*\]", clean)
    search_targets = []
    if m_br and "star" not in m_br.group(1).lower() and "unit" not in m_br.group(1).lower() and "dk " not in m_br.group(1).lower():
        search_targets.append(m_br.group(1).strip().lower())
    search_targets.append(low_clean)

    for tgt in search_targets:
        found = False
        for phrase, canon in PICK_TEXT_STAT_ALIASES:
            if phrase in tgt:
                stat_type = canon
                found = True
                break
        if found:
            break

    if stat_type == "strikeouts" and sport.upper() == "MLB":
        stat_type = "pitcher_strikeouts"

    # Extract player name before (Team) or before OVER/UNDER/O8.5/U18.5
    player_part = clean
    if m_dir:
        player_part = clean[: m_dir.start()].strip()
    has_paren_team = "(" in (clean[: m_dir.start()] if m_dir else clean) and ")" in (clean[: m_dir.start()] if m_dir else clean)
    player_part = re.sub(r"\([^)]*\)", "", player_part).strip(" -–—[]!*")
    # Guard against full-game / half totals like "Brewers at Rays", "Golden State Warriors - Memphis Grizzlies U224.5", "SEA-LV 2H U19.5"
    is_game_matchup = (
        bool(re.search(r"\b(at|vs\.?|@|1H|2H|1Q|2Q|3Q|4Q|1P|2P|3P)\b", player_part, flags=re.IGNORECASE))
        or bool(re.match(r"^[A-Z]{2,4}-[A-Z]{2,4}(?:\s|$)", player_part.strip()))
        or (" - " in player_part)
        or ("-" in player_part and stat_type == "other" and not has_paren_team)
    )
    words = [w for w in re.findall(r"[A-Za-z.'\-]+", player_part) if len(w) >= 1]
    player_name = " ".join(words).strip() if (not is_game_matchup and len(words) >= 2) else ""

    # Require either a recognized player stat keyword (Points, Rebounds, Yards, PRA, etc.) OR a parenthesized team
    is_player_prop = bool(player_name and (stat_type != "other" or (has_paren_team and m_dir is not None)))
    return {
        "player_name": player_name,
        "stat_type": stat_type,
        "direction": direction,
        "line_value": line_val,
        "odds_am": odds_am,
        "bolt_edge_pct": bolt_edge_pct,
        "is_player_prop": is_player_prop,
    }


def _stat_compatible(pick_stat: str, pm_stat: str) -> bool:
    if not pick_stat or pick_stat == "other" or not pm_stat or pm_stat == "other":
        return True
    if pick_stat == pm_stat:
        return True
    synonyms = (
        {"strikeouts", "pitcher_strikeouts", "batter_strikeouts"},
        {"shots", "shots_on_goal"},
        {"threes", "made_threes"},
        {"pass_tds", "touchdowns"},
    )
    for grp in synonyms:
        if pick_stat in grp and pm_stat in grp:
            return True
    return False


def sync_pikkit_props_to_temp_picks(conn, days: int = 35) -> Dict[str, int]:
    """
    1. Ensures prop columns exist on temp.picks & sports.pikkit_prop_markets.
    2. Repairs any VSiN BOLT / JOLT / DrChao player props missing `prop = TRUE`.
    3. Computes `score_50_50 = 0.50 * OpenAI + 0.50 * Claude` and structured prop fields.
    4. Links `temp.picks` player props to `sports.pikkit_prop_markets` (by sports_data_id / pk_id
       + player name + stat_type + closest line), persisting Pikkit Over/Under counts, Over %,
       and Contrarian Crowd Delta directly on `temp.picks`!
    """
    stats = {"repaired_prop_flags": 0, "updated_picks": 0, "matched_pikkit": 0}
    with conn.cursor() as cur:
        ensure_pikkit_prop_table(cur)
        ensure_temp_picks_prop_columns(cur)

        # Repair obvious player props in temp.picks where prop was False/NULL (e.g. !*BOLT*... Edge)
        cur.execute(
            """
            SELECT mid, expert_name, pick_text, sport, prop
            FROM temp.picks
            WHERE COALESCE(created_at, NOW()) >= NOW() - (%s || ' days')::interval
              AND (prop IS NOT TRUE)
              AND (
                    pick_text ILIKE '%%*BOLT*%%'
                 OR pick_text ILIKE '%%*JOLT*%%'
                 OR expert_name IN ('VSiN BOLT', 'VSiN JOLT', 'DrChao')
              )
            """,
            (str(days),),
        )
        for mid, exp_name, ptxt, sp, cur_prop in cur.fetchall():
            parsed = parse_pick_text_prop_details(ptxt or "", sport=sp or "")
            if parsed["is_player_prop"]:
                cur.execute("UPDATE temp.picks SET prop = TRUE WHERE mid = %s", (mid,))
                stats["repaired_prop_flags"] += 1

        # Load recent prop markets indexed by sports_data_id AND pk_event_id
        cur.execute(
            """
            SELECT id, pk_event_id, sports_data_id, sport, player_name, market_display,
                   stat_type, line_value, over_picks, under_picks,
                   COALESCE(paired_picks, market_total_picks, pop_pick_count, 0) AS total_picks,
                   over_pick_pct, over_odds_am, under_odds_am,
                   dk_line, dk_over_odds_am, dk_under_odds_am, dk_line_diff, dk_edge_pct
            FROM sports.pikkit_prop_markets
            WHERE COALESCE(game_date, created_at::timestamp) >= CURRENT_DATE - (%s || ' days')::interval
            """,
            (str(days + 3),),
        )
        by_sd: Dict[int, List[Tuple[Any, ...]]] = {}
        by_pk: Dict[str, List[Tuple[Any, ...]]] = {}
        for pm in cur.fetchall():
            if pm[2]:
                by_sd.setdefault(int(pm[2]), []).append(pm)
            if pm[1]:
                by_pk.setdefault(str(pm[1]), []).append(pm)

        # Fetch all recent player props from temp.picks
        cur.execute(
            """
            SELECT p.mid, p.sport, p.expert_name, p.pick_text, p.sports_data_id,
                   p.score_openai, p.score_claude, p.prop_source,
                   p.dk_edge_pct, d.pk_id, d.sport AS g_sport
            FROM temp.picks p
            LEFT JOIN sports.data d ON d.id = p.sports_data_id
            WHERE p.prop IS TRUE
              AND COALESCE(p.created_at, NOW()) >= NOW() - (%s || ' days')::interval
            """,
            (str(days),),
        )
        prop_rows = cur.fetchall()

        for (
            mid, sp, exp_name, ptxt, sd_id,
            s_oai, s_cld, existing_src,
            existing_dk_edge, pk_id, g_sport,
        ) in prop_rows:
            eff_sport = (sp or g_sport or "").strip().upper()
            parsed = parse_pick_text_prop_details(ptxt or "", sport=eff_sport)
            p_source = classify_prop_source(exp_name or "", ptxt or "", existing_src or "")
            s50 = compute_50_50_prop_score(s_oai, s_cld)
            p_name = parsed["player_name"] or None
            p_stat = parsed["stat_type"] if parsed["stat_type"] != "other" else None
            p_dir = parsed["direction"]
            p_line = parsed["line_value"]
            bolt_edge = parsed["bolt_edge_pct"]

            cands: List[Tuple[Any, ...]] = []
            if sd_id and int(sd_id) in by_sd:
                cands.extend(by_sd[int(sd_id)])
            if pk_id and str(pk_id) in by_pk:
                seen_ids = {c[0] for c in cands}
                for c_row in by_pk[str(pk_id)]:
                    if c_row[0] not in seen_ids:
                        cands.append(c_row)

            best_pm = None
            if cands and p_name:
                p_norm = _norm_alpha(p_name)
                p_tokens = p_norm.split()
                p_last = p_tokens[-1] if p_tokens else ""
                scored_cands = []
                for pm in cands:
                    pm_name = _norm_alpha(pm[4] or pm[5] or "")
                    if not pm_name:
                        continue
                    exact_name = (pm_name == p_norm) or (p_norm in pm_name) or (pm_name in p_norm)
                    last_match = bool(p_last and len(p_last) >= 3 and p_last in pm_name.split())
                    if not (exact_name or last_match):
                        continue
                    if not _stat_compatible(p_stat or "other", pm[6] or "other"):
                        continue
                    line_dist = abs(float(pm[7]) - float(p_line)) if (pm[7] is not None and p_line is not None) else 0.0
                    max_link_dist = 12.0 if "yards" in str(pm[6] or "") else 2.5
                    if pm[7] is not None and p_line is not None and line_dist > max_link_dist:
                        # Do not attach an SGP alternate milestone (e.g. 14.5 @ -441) onto a 21.5 main-line prop
                        continue
                    has_pct = 1 if pm[11] is not None else 0
                    slips = int(pm[10] or 0)
                    scored_cands.append((1 if exact_name else 0, has_pct, -line_dist, slips, pm))
                if scored_cands:
                    scored_cands.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
                    best_pm = scored_cands[0][4]

            if best_pm is not None:
                pm_id = int(best_pm[0])
                pm_line = float(best_pm[7]) if best_pm[7] is not None else None
                o_picks = int(best_pm[8]) if best_pm[8] is not None else None
                u_picks = int(best_pm[9]) if best_pm[9] is not None else None
                tot_picks = int(best_pm[10] or 0)
                o_pct = float(best_pm[11]) if best_pm[11] is not None else None
                u_pct = round(100.0 - o_pct, 2) if o_pct is not None else None
                crowd_delta = None
                if o_pct is not None:
                    # Positive crowd_delta = pick is fading the Pikkit public majority!
                    if p_dir == "UNDER":
                        crowd_delta = round(2.0 * o_pct - 100.0, 2)
                    elif p_dir == "OVER":
                        crowd_delta = round(100.0 - 2.0 * o_pct, 2)
                o_am = int(best_pm[12]) if best_pm[12] is not None else None
                u_am = int(best_pm[13]) if best_pm[13] is not None else None
                pm_dk_line = float(best_pm[14]) if best_pm[14] is not None else None
                pm_dk_odds = (
                    int(best_pm[15]) if (p_dir == "OVER" and best_pm[15] is not None)
                    else (int(best_pm[16]) if (p_dir == "UNDER" and best_pm[16] is not None) else None)
                )
                pm_dk_diff = float(best_pm[17]) if best_pm[17] is not None else None
                pm_dk_edge = float(best_pm[18]) if best_pm[18] is not None else bolt_edge

                cur.execute(
                    """
                    UPDATE temp.picks
                    SET prop_source = %s,
                        player_name = COALESCE(%s, player_name),
                        prop_stat_type = COALESCE(%s, prop_stat_type),
                        prop_direction = COALESCE(%s, prop_direction),
                        prop_line = COALESCE(%s, prop_line),
                        pk_prop_market_id = %s,
                        pk_prop_line = %s,
                        pk_over_picks = %s,
                        pk_under_picks = %s,
                        pk_total_picks = %s,
                        pk_over_pct = %s,
                        pk_under_pct = %s,
                        pk_crowd_delta = %s,
                        pk_over_odds = %s,
                        pk_under_odds = %s,
                        dk_prop_line = COALESCE(dk_prop_line, %s),
                        dk_prop_odds = COALESCE(dk_prop_odds, %s),
                        dk_line_diff = COALESCE(dk_line_diff, %s),
                        dk_edge_pct = COALESCE(%s, dk_edge_pct),
                        score_50_50 = COALESCE(%s, score_50_50)
                    WHERE mid = %s
                    """,
                    (
                        p_source, p_name, p_stat or best_pm[6], p_dir, p_line,
                        pm_id, pm_line, o_picks, u_picks, tot_picks,
                        o_pct, u_pct, crowd_delta, o_am, u_am,
                        pm_dk_line, pm_dk_odds, pm_dk_diff, pm_dk_edge,
                        s50, mid,
                    ),
                )
                if s50 is not None or s_oai is not None or s_cld is not None:
                    cur.execute(
                        """
                        UPDATE sports.pikkit_prop_markets
                        SET linked_mid = COALESCE(linked_mid, %s),
                            score_openai = COALESCE(%s, score_openai),
                            score_claude = COALESCE(%s, score_claude),
                            score_50_50 = COALESCE(%s, score_50_50)
                        WHERE id = %s
                        """,
                        (mid, s_oai, s_cld, s50, pm_id),
                    )
                stats["matched_pikkit"] += 1
                stats["updated_picks"] += 1
            else:
                cur.execute(
                    """
                    UPDATE temp.picks
                    SET prop_source = %s,
                        player_name = COALESCE(%s, player_name),
                        prop_stat_type = COALESCE(%s, prop_stat_type),
                        prop_direction = COALESCE(%s, prop_direction),
                        prop_line = COALESCE(%s, prop_line),
                        dk_edge_pct = COALESCE(%s, dk_edge_pct),
                        score_50_50 = COALESCE(%s, score_50_50)
                    WHERE mid = %s
                    """,
                    (p_source, p_name, p_stat, p_dir, p_line, bolt_edge, s50, mid),
                )
                stats["updated_picks"] += 1

    if not getattr(conn, "autocommit", False):
        conn.commit()
    return stats


def stable_prop_mid(sd_id: int, player_norm: str, stat_canon: str, direction: str) -> int:
    """Deterministic 9-digit mid in [800_000_000, 899_999_999] for a (game, player, stat, direction) prop."""
    import hashlib
    key = f"DK_PROP|{sd_id}|{player_norm}|{stat_canon}|{direction}".encode("utf-8")
    digest = hashlib.md5(key).hexdigest()
    return 800000000 + (int(digest[:8], 16) % 99000000)


def does_pikkit_prop_qualify_for_pregame_analysis(
    sport: str,
    stat_canon: str,
    line_val: Optional[float],
    over_odds_am: Optional[int],
    under_odds_am: Optional[int],
    over_pick_pct: Optional[float],
    paired_picks: Optional[int],
    direction: Optional[str] = None,
) -> Optional[str]:
    """
    Returns the qualifying direction ('UNDER' or 'OVER') ONLY if a Pikkit/DK prop meets the
    tightened V3 'All Stars Align' criteria for `#goldmine-props` / `#propawinnabaego`:
      • UNDER: NBA/NHL/MLB true mainline (`line_val > 0.5`, `-126 <= u_am <= -101`, `o_am > -135`),
        `>= 94.0%` Over (`paired >= 44` in NBA) or `>= 93.5%` (`paired >= 60` in NHL/MLB),
        AND (`o_am < u_am` cheap Under OR `stat == 'threes'` OR `>= 96.5%` Over with `>= 55` slips).
      • OVER: NBA/MLB non-threes/non-rebounds `line_val >= 4.5`, `-132 <= o_am <= -105`,
        `-114 <= u_am <= 110`, strict `o_am < u_am`, `10.0 <= over_pick_pct <= 28.0`, `paired >= 32`.
    """
    if line_val is None or over_pick_pct is None:
        return None
    ln_f = float(line_val)
    if ln_f <= 0.5:
        return None
    paired_i = int(paired_picks or 0)
    if paired_i < 32:
        return None
    sp = (sport or "").strip().upper()
    st_clean = (stat_canon or "").strip().lower()
    ob_f = float(over_pick_pct)
    o_am = int(over_odds_am) if over_odds_am is not None else -110
    u_am = int(under_odds_am) if under_odds_am is not None else -110
    if o_am < -135 or u_am < -135 or o_am > 112 or u_am > 112:
        return None

    # 1. V3 All-Stars-Align UNDER criteria:
    if (
        (direction in (None, "UNDER"))
        and sp in ("NBA", "NHL", "MLB")
        and o_am > -135
        and -126 <= u_am <= -101
        and (
            (sp == "NBA" and ob_f >= 94.0 and paired_i >= 44)
            or (sp in ("NHL", "MLB") and ob_f >= 93.5 and paired_i >= 60)
        )
        and (o_am < u_am or st_clean == "threes" or (ob_f >= 96.5 and paired_i >= 55))
    ):
        return "UNDER"

    # 2. V3 All-Stars-Align Contrarian OVER criteria (NBA/MLB only, non-threes/non-rebounds, ln >= 4.5):
    if (
        (direction in (None, "OVER"))
        and sp in ("NBA", "MLB")
        and st_clean not in ("threes", "rebounds")
        and ln_f >= 4.5
        and -132 <= o_am <= -105
        and -114 <= u_am <= 110
        and o_am < u_am
        and 10.0 <= ob_f <= 28.0
        and paired_i >= 32
    ):
        return "OVER"

    return None


def upsert_qualifying_prop_to_temp_picks(
    cur,
    *,
    sports_data_id: int,
    sport: str,
    away_team: str,
    home_team: str,
    player_name: str,
    stat_canon: str,
    direction: str,
    line_val: float,
    odds_am: int,
    vsingameid: Optional[str] = None,
    expert_name: str = "DK Differential",
    prop_source: str = "dk_diff",
    pk_prop_market_id: Optional[int] = None,
    pk_over_pct: Optional[float] = None,
    pk_total_picks: Optional[int] = None,
    dk_prop_line: Optional[float] = None,
    dk_prop_odds: Optional[int] = None,
    dk_consensus_line: Optional[float] = None,
    dk_line_diff: Optional[float] = None,
    dk_edge_pct: Optional[float] = None,
    score_openai: Optional[float] = None,
    score_claude: Optional[float] = None,
    score_50_50: Optional[float] = None,
    ai_summary: Optional[str] = None,
) -> int:
    """
    Records a qualifying pre-game (~T-30m) Pikkit / Goldmine / Propawinnabaego prop in `temp.picks`
    without EVER creating duplicate rows or clearing existing AI scores when Pikkit slip counts update.
    Returns the canonical `mid`.
    """
    sd_id = int(sports_data_id)
    p_norm = _norm_alpha(player_name or "")
    st_clean = (stat_canon or "other").strip().lower()
    p_dir = (direction or "UNDER").strip().upper()
    canon_mid = stable_prop_mid(sd_id, p_norm, st_clean, p_dir)

    stat_label = st_clean.replace("_", " ").title()
    clean_pick_text = (
        f"{away_team} at {home_team} {player_name} "
        f"{p_dir} {float(line_val):g} ({int(odds_am):+d}) [ {stat_label} ]"
    ).strip()

    u_pct = round(100.0 - float(pk_over_pct), 2) if pk_over_pct is not None else None
    c_delta = None
    if pk_over_pct is not None:
        c_delta = round(2.0 * float(pk_over_pct) - 100.0, 2) if p_dir == "UNDER" else round(100.0 - 2.0 * float(pk_over_pct), 2)

    # Check if a row already exists in temp.picks for this (sports_data_id, player, stat, direction)
    cur.execute(
        """
        SELECT mid, score_openai, score_claude, score_50_50
        FROM temp.picks
        WHERE mid = %s
           OR (
               sports_data_id = %s
               AND prop IS TRUE
               AND COALESCE(prop_source, '') IN ('dk_diff', 'pikkit_fade')
               AND LOWER(COALESCE(player_name, '')) = LOWER(%s)
               AND LOWER(COALESCE(prop_stat_type, '')) = LOWER(%s)
               AND UPPER(COALESCE(prop_direction, '')) = %s
           )
        ORDER BY (score_openai IS NOT NULL OR score_claude IS NOT NULL) DESC,
                 (mid = %s) DESC,
                 created_at ASC
        LIMIT 1
        """,
        (canon_mid, sd_id, player_name, st_clean, p_dir, canon_mid),
    )
    existing = cur.fetchone()

    if existing:
        keep_mid = int(existing[0])
        cur.execute(
            """
            UPDATE temp.picks
            SET prop_line = COALESCE(%s, prop_line),
                pk_prop_market_id = COALESCE(%s, pk_prop_market_id),
                pk_over_pct = COALESCE(%s, pk_over_pct),
                pk_under_pct = COALESCE(%s, pk_under_pct),
                pk_total_picks = COALESCE(%s, pk_total_picks),
                pk_crowd_delta = COALESCE(%s, pk_crowd_delta),
                dk_prop_line = COALESCE(%s, dk_prop_line),
                dk_prop_odds = COALESCE(%s, dk_prop_odds),
                dk_consensus_line = COALESCE(%s, dk_consensus_line),
                dk_line_diff = COALESCE(%s, dk_line_diff),
                dk_edge_pct = COALESCE(%s, dk_edge_pct),
                score_openai = COALESCE(score_openai, %s),
                score_claude = COALESCE(score_claude, %s),
                score_50_50 = COALESCE(score_50_50, %s),
                ai_summary = COALESCE(ai_summary, %s),
                modified_at = NOW()
            WHERE mid = %s
            """,
            (
                float(line_val),
                pk_prop_market_id,
                pk_over_pct,
                u_pct,
                pk_total_picks,
                c_delta,
                dk_prop_line if dk_prop_line is not None else float(line_val),
                dk_prop_odds if dk_prop_odds is not None else int(odds_am),
                dk_consensus_line,
                dk_line_diff,
                dk_edge_pct,
                score_openai,
                score_claude,
                score_50_50,
                ai_summary,
                keep_mid,
            ),
        )
        return keep_mid

    cur.execute(
        """
        INSERT INTO temp.picks (
            mid, vsingameid, sports_data_id, sport, expert_name,
            pick_text, prop, prop_source, player_name, prop_stat_type,
            prop_direction, prop_line, pk_prop_market_id,
            pk_over_pct, pk_under_pct, pk_total_picks, pk_crowd_delta,
            dk_prop_line, dk_prop_odds, dk_consensus_line, dk_line_diff, dk_edge_pct,
            score_openai, score_claude, score_50_50, ai_summary,
            created_at, modified_at
        )
        VALUES (
            %s, %s, %s, %s, %s,
            %s, TRUE, %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            NOW(), NOW()
        )
        ON CONFLICT (mid) DO UPDATE SET
            sports_data_id = EXCLUDED.sports_data_id,
            prop = TRUE,
            player_name = COALESCE(temp.picks.player_name, EXCLUDED.player_name),
            prop_stat_type = COALESCE(temp.picks.prop_stat_type, EXCLUDED.prop_stat_type),
            prop_direction = COALESCE(temp.picks.prop_direction, EXCLUDED.prop_direction),
            prop_line = COALESCE(EXCLUDED.prop_line, temp.picks.prop_line),
            pk_prop_market_id = COALESCE(EXCLUDED.pk_prop_market_id, temp.picks.pk_prop_market_id),
            pk_over_pct = COALESCE(EXCLUDED.pk_over_pct, temp.picks.pk_over_pct),
            pk_under_pct = COALESCE(EXCLUDED.pk_under_pct, temp.picks.pk_under_pct),
            pk_total_picks = COALESCE(EXCLUDED.pk_total_picks, temp.picks.pk_total_picks),
            pk_crowd_delta = COALESCE(EXCLUDED.pk_crowd_delta, temp.picks.pk_crowd_delta),
            dk_prop_line = COALESCE(EXCLUDED.dk_prop_line, temp.picks.dk_prop_line),
            dk_prop_odds = COALESCE(EXCLUDED.dk_prop_odds, temp.picks.dk_prop_odds),
            dk_consensus_line = COALESCE(EXCLUDED.dk_consensus_line, temp.picks.dk_consensus_line),
            dk_line_diff = COALESCE(EXCLUDED.dk_line_diff, temp.picks.dk_line_diff),
            dk_edge_pct = COALESCE(EXCLUDED.dk_edge_pct, temp.picks.dk_edge_pct),
            score_openai = COALESCE(temp.picks.score_openai, EXCLUDED.score_openai),
            score_claude = COALESCE(temp.picks.score_claude, EXCLUDED.score_claude),
            score_50_50 = COALESCE(temp.picks.score_50_50, EXCLUDED.score_50_50),
            ai_summary = COALESCE(temp.picks.ai_summary, EXCLUDED.ai_summary),
            modified_at = NOW()
        """,
        (
            canon_mid,
            str(vsingameid or f"{sport}_{sd_id}"),
            sd_id,
            sport,
            expert_name,
            clean_pick_text,
            prop_source,
            player_name,
            st_clean,
            p_dir,
            float(line_val),
            pk_prop_market_id,
            pk_over_pct,
            u_pct,
            pk_total_picks,
            c_delta,
            dk_prop_line if dk_prop_line is not None else float(line_val),
            dk_prop_odds if dk_prop_odds is not None else int(odds_am),
            dk_consensus_line,
            dk_line_diff,
            dk_edge_pct,
            score_openai,
            score_claude,
            score_50_50,
            ai_summary,
        ),
    )
    return canon_mid


GOLDEN_PROP_CI_GLOSSARY_URL = "https://betsy.gpt-bet.com/betsy/decision-tree/glossary/#prop-ability-ci"


def refresh_pikkit_props_for_games(conn, sports_data_ids: List[int], sync_days: int = 7) -> Dict[str, Any]:
    """
    Immediately refreshes Pikkit event & player prop data for newly linked `sports_data_ids`
    and syncs `sports.pikkit_prop_markets` onto `temp.picks` so AI models have up-to-the-minute
    Pikkit prop splits in their prompt context.
    """
    import os
    import subprocess
    import sys
    from pathlib import Path

    clean_ids = sorted({int(x) for x in (sports_data_ids or []) if x is not None and int(x) > 0})
    summary: Dict[str, Any] = {"refreshed_events": 0, "synced_picks": 0, "sports_data_ids": clean_ids}
    if not clean_ids:
        return summary

    repo_dir = Path(__file__).resolve().parent
    missing_pk_sports = set()
    rows_to_refresh = []

    try:
        with conn.cursor() as cur:
            ensure_pikkit_prop_table(cur)
            ensure_temp_picks_prop_columns(cur)
            cur.execute(
                """
                SELECT id, pk_id, sport, away_team, home_team, date, is_final
                FROM sports.data
                WHERE id = ANY(%s)
                """,
                (clean_ids,),
            )
            for r in cur.fetchall():
                sd_id, pk_id, sp, aw, hm, gdate, is_fin = r
                if is_fin:
                    continue
                if pk_id and str(pk_id).strip():
                    rows_to_refresh.append((int(sd_id), str(pk_id).strip(), str(sp or "")))
                elif sp:
                    missing_pk_sports.add(str(sp).strip().upper())
    except Exception as exc:
        print(f"[pikkit_props_store] Warning querying sports.data for Pikkit prop refresh: {exc}")

    # 1. If any linked game lacks a pk_id, run pikkit_get_today.py for that sport to link & seed props
    for sp in sorted(missing_pk_sports):
        try:
            cmd = [sys.executable, str(repo_dir / "pikkit_get_today.py"), "--sport", sp]
            subprocess.run(cmd, cwd=str(repo_dir), timeout=45, check=False)
        except Exception as exc:
            print(f"[pikkit_props_store] Warning running pikkit_get_today for {sp}: {exc}")

    if missing_pk_sports:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, pk_id, sport
                    FROM sports.data
                    WHERE id = ANY(%s) AND pk_id IS NOT NULL AND pk_id <> ''
                    """,
                    (clean_ids,),
                )
                seen_sd = {x[0] for x in rows_to_refresh}
                for sd_id, pk_id, sp in cur.fetchall():
                    if int(sd_id) not in seen_sd:
                        rows_to_refresh.append((int(sd_id), str(pk_id).strip(), str(sp or "")))
        except Exception:
            pass

    # 2. Immediately refresh each linked game's Pikkit event payload & prop markets
    for sd_id, pk_id, sp in rows_to_refresh:
        try:
            cmd = [
                sys.executable,
                str(repo_dir / "pikkit_refresh_event.py"),
                "--sports-data-id",
                str(sd_id),
                "--sleep",
                "10",
            ]
            res = subprocess.run(cmd, cwd=str(repo_dir), timeout=40, check=False)
            if res.returncode == 0:
                summary["refreshed_events"] += 1
        except Exception as exc:
            print(f"[pikkit_props_store] Warning refreshing Pikkit event for sports_data_id={sd_id}: {exc}")

    # 3. Sync Pikkit prop markets onto temp.picks
    try:
        sync_stats = sync_pikkit_props_to_temp_picks(conn, days=sync_days)
        summary["synced_picks"] = sync_stats.get("matched_pikkit", 0)
    except Exception as exc:
        print(f"[pikkit_props_store] Warning syncing Pikkit props to temp.picks: {exc}")

    return summary


def estimate_golden_prop_ability(
    direction: Optional[str] = None,
    over_pct: Optional[float] = None,
    total_picks: Optional[int] = None,
    over_picks: Optional[int] = None,
    under_picks: Optional[int] = None,
    over_odds_am: Optional[int] = None,
    under_odds_am: Optional[int] = None,
    game_date: Optional[datetime] = None,
    score_50_50: Optional[float] = None,
    score_openai: Optional[float] = None,
    score_claude: Optional[float] = None,
    sport: str = "",
    ci_url: str = GOLDEN_PROP_CI_GLOSSARY_URL,
    *,
    prop_direction: Optional[str] = None,
    under_pct: Optional[float] = None,
    over_odds: Optional[int] = None,
    under_odds: Optional[int] = None,
    hours_to_start: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """
    Estimates the % chance that a player prop will qualify as a 'Golden' prop (#goldmine-props)
    by game time given current Pikkit crowd split numbers, slip volume, time remaining until kickoff,
    book odds shading, and AI 50/50 score.

    Rules:
    - If there are NO slips (`total_picks is None or total_picks <= 0`), returns `None` (leave it out entirely).
    - If there are only a few slips (`1 <= total_picks < 15`), indicates which way it is leaning by
      putting the directional percentage on either side of 100 (`>100%` = leaning toward Golden threshold,
      `<100%` = leaning away from Golden threshold, plus the `Over X% / Under Y%` split of 100%)
      and indicates prediction strength via the 95% confidence interval (`<ci_url|CI:>`).
    """
    import math

    if direction is None and prop_direction is not None:
        direction = prop_direction
    if over_odds_am is None and over_odds is not None:
        over_odds_am = over_odds
    if under_odds_am is None and under_odds is not None:
        under_odds_am = under_odds

    n = int(total_picks or 0)
    if n <= 0 and (over_picks or under_picks):
        n = int(over_picks or 0) + int(under_picks or 0)
    if over_pct is None and under_pct is not None:
        over_pct = 100.0 - float(under_pct)
    elif over_pct is None and n > 0 and over_picks is not None:
        over_pct = (100.0 * float(over_picks)) / float(n)
    if n <= 0 or over_pct is None:
        return None

    o_pct = max(0.0, min(100.0, float(over_pct)))
    u_pct = round(100.0 - o_pct, 1)
    p_dir = (direction or "UNDER").strip().upper()
    sp = (sport or "NBA").strip().upper()

    # Determine hours remaining until game time
    hours_rem = float(hours_to_start) if hours_to_start is not None else 3.0
    if hours_to_start is None and isinstance(game_date, datetime):
        now_ny = datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
        g_naive = game_date.replace(tzinfo=None)
        if g_naive.hour == 0 and g_naive.minute == 0:
            hours_rem = 6.0
        else:
            hours_rem = max(0.0, (g_naive - now_ny).total_seconds() / 3600.0)

    # Project game-time slip volume N_T0 based on pre-game arrival curve
    projected_slips = int(round(n * (1.0 + 0.40 * min(18.0, max(0.0, hours_rem)))))

    # Target crowd threshold & minimum game-time slips for #goldmine-props qualification:
    # - UNDER prop: contrarian fade requires Public Over % >= 72% (Engine 3B, >=25 slips) or >= 94% (Engine 1, >=44 slips)
    # - OVER prop: contrarian fade requires Public Under % >= 55% (Over % <= 45%, Engine 3C, >=20 slips) or >= 75% (Engine 2, >=32 slips)
    if p_dir == "UNDER":
        fav_crowd_pct = o_pct
        target_crowd_pct = 72.0
        sniper_crowd_pct = 94.0 if sp == "NBA" else 93.5
        target_slips = 25
        book_shade_bonus = 0.06 if (under_odds_am is not None and -128 <= int(under_odds_am) <= -101) else 0.0
    else:
        fav_crowd_pct = u_pct
        target_crowd_pct = 55.0
        sniper_crowd_pct = 75.0
        target_slips = 20
        book_shade_bonus = 0.06 if (over_odds_am is not None and -135 <= int(over_odds_am) <= -101) else 0.0

    # Bayesian Beta posterior shrinkage toward prior (Over 75% / Under 25% empirical retail baseline)
    prior_weight = 4.0
    prior_fav = 75.0 if p_dir == "UNDER" else 25.0
    post_fav_pct = (n * fav_crowd_pct + prior_weight * prior_fav) / (n + prior_weight)
    post_sd_pct = 100.0 * math.sqrt(
        max(0.01, (post_fav_pct / 100.0) * (1.0 - post_fav_pct / 100.0)) / (n + prior_weight + 1.0)
    )
    # Add drift uncertainty for remaining hours until kickoff
    drift_sd_pct = min(14.0, 2.2 * math.sqrt(max(0.0, min(16.0, hours_rem))))
    eff_sd_pct = math.sqrt(post_sd_pct ** 2 + drift_sd_pct ** 2)

    # Normal CDF approximation via math.erf for P(Crowd_T0 >= target_crowd_pct)
    z_target = (post_fav_pct - target_crowd_pct) / max(1.0, eff_sd_pct)
    p_crowd = 0.5 * (1.0 + math.erf(z_target / math.sqrt(2.0)))

    z_sniper = (post_fav_pct - sniper_crowd_pct) / max(1.0, eff_sd_pct)
    p_sniper = 0.5 * (1.0 + math.erf(z_sniper / math.sqrt(2.0)))

    # Probability of reaching minimum game-time slip threshold (target_slips)
    if n >= target_slips:
        p_vol = 0.98
    else:
        vol_ratio = projected_slips / float(max(1, target_slips))
        p_vol = max(0.15, min(0.96, 1.0 - math.exp(-1.45 * vol_ratio)))

    # AI 50/50 factor if available
    ai_val = compute_50_50_prop_score(score_openai, score_claude) if score_50_50 is None else float(score_50_50)
    ai_mult = 1.0
    if ai_val is not None:
        if p_dir == "UNDER" and ai_val >= 7.4:
            # Engine 3A already qualifies at 50/50 AI >= 7.4
            p_crowd = max(p_crowd, 0.88)
        elif ai_val >= 7.0:
            ai_mult = 1.08
        elif ai_val < 5.5:
            ai_mult = 0.65

    raw_prob = min(0.99, max(0.01, (0.78 * p_crowd * p_vol + 0.22 * p_sniper * p_vol + book_shade_bonus) * ai_mult))
    prob_pct = int(round(100.0 * raw_prob))

    # 95% Confidence Interval width scales inversely with sqrt(n) and shrinks as game time approaches
    ci_half_width = int(round(max(4.0, min(42.0, 196.0 * (eff_sd_pct / 100.0)))))
    ci_low = max(1, prob_pct - ci_half_width)
    ci_high = min(99, prob_pct + ci_half_width)

    # 100-centered directional lean percentage:
    # 100% = right on the Golden crowd threshold; >100% (e.g. 114%) = leaning Golden; <100% (e.g. 86%) = leaning non-Golden
    lean_100_pct = round(100.0 + (fav_crowd_pct - target_crowd_pct), 1)
    is_few_slips = n < 15
    is_probable_golden = prob_pct >= 25 or fav_crowd_pct >= (target_crowd_pct - 10.0) or (ai_val is not None and ai_val >= 7.0)

    ci_link = f"<{ci_url}|CI:>"
    if is_few_slips:
        lean_dir = "Golden lean" if lean_100_pct >= 100.0 else "Below Golden threshold"
        slack_str = (
            f"Prop-ability of being Golden: *{prob_pct}%* "
            f"_(Early {n}-slip lean: `{lean_100_pct:.0f}%` [{lean_dir} vs 100% baseline; "
            f"Over `{o_pct:.0f}%` / Under `{u_pct:.0f}%`] | {ci_link} `±{ci_half_width}%` [`{ci_low}%–{ci_high}%`])_"
        )
        plain_str = (
            f"Prop-ability of being Golden: {prob_pct}% "
            f"(Early {n}-slip lean: {lean_100_pct:.0f}% [{lean_dir} vs 100% baseline; "
            f"Over {o_pct:.0f}% / Under {u_pct:.0f}%] | CI: ±{ci_half_width}% [{ci_low}%–{ci_high}%])"
        )
    else:
        slack_str = (
            f"Prop-ability of being Golden: *{prob_pct}%* "
            f"_(Over `{o_pct:.1f}%` / Under `{u_pct:.1f}%` on `{n}` slips, `{lean_100_pct:.0f}%` Golden index | "
            f"{ci_link} `±{ci_half_width}%` [`{ci_low}%–{ci_high}%`])_"
        )
        plain_str = (
            f"Prop-ability of being Golden: {prob_pct}% "
            f"(Over {o_pct:.1f}% / Under {u_pct:.1f}% on {n} slips, {lean_100_pct:.0f}% Golden index | "
            f"CI: ±{ci_half_width}% [{ci_low}%–{ci_high}%])"
        )

    return {
        "prob_pct": prob_pct,
        "ci_half_width": ci_half_width,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "lean_100_pct": lean_100_pct,
        "is_few_slips": is_few_slips,
        "is_probable_golden": is_probable_golden,
        "total_picks": n,
        "over_pct": o_pct,
        "under_pct": u_pct,
        "slack_text": slack_str,
        "slack_line": slack_str,
        "plain_text": plain_str,
    }


def format_prop_market_telemetry_markdown(
    cur,
    pick_text: str,
    sports_data_id: Optional[int] = None,
    mid: Optional[int] = None,
    sport: str = "",
) -> str:
    """
    Returns a Markdown section containing Pikkit pre-game prop crowd splits (Over % vs Under %,
    slip count, Contrarian Crowd Delta), Golden Prop probability + CI, and DraftKings line/odds
    differential for AI prompt injection.
    """
    try:
        ensure_temp_picks_prop_columns(cur)
        row = None
        if mid is not None:
            cur.execute(
                """
                SELECT p.prop_source, p.player_name, p.prop_stat_type, p.prop_direction, p.prop_line,
                       p.pk_prop_line, p.pk_over_picks, p.pk_under_picks, p.pk_total_picks,
                       p.pk_over_pct, p.pk_under_pct, p.pk_crowd_delta, p.pk_over_odds, p.pk_under_odds,
                       p.dk_prop_line, p.dk_prop_odds, p.dk_consensus_line, p.dk_line_diff, p.dk_edge_pct,
                       p.score_50_50, p.score_openai, p.score_claude, d.date
                FROM temp.picks p
                LEFT JOIN sports.data d ON d.id = p.sports_data_id
                WHERE p.mid = %s
                """,
                (int(mid),),
            )
            row = cur.fetchone()

        parsed = parse_pick_text_prop_details(pick_text or "", sport=sport)
        if not row and not parsed.get("is_player_prop"):
            return ""

        lines = [
            "",
            "### 🎯 Player Prop Market Telemetry (Pikkit Crowd Splits & DraftKings Differential)",
        ]
        if row:
            (
                p_src, p_name, p_stat, p_dir, p_line,
                pk_line, pk_o, pk_u, pk_tot,
                pk_o_pct, pk_u_pct, pk_delta, pk_o_am, pk_u_am,
                dk_line, dk_odds, dk_cons, dk_diff, dk_edge,
                s50, s_oai, s_cld, g_date,
            ) = row
            eff_dir = p_dir or parsed.get("direction")
            lines.append(
                f"- **Parsed Prop Target**: `{p_name or parsed.get('player_name') or 'Player'}` — "
                f"`{eff_dir}` `{p_line if p_line is not None else parsed.get('line_value')}` "
                f"`{p_stat or parsed.get('stat_type')}` (Source: `{p_src or 'curated'}`)"
            )
            if pk_o_pct is not None and (pk_tot or 0) > 0:
                delta_str = f"{pk_delta:+.1f}%" if pk_delta is not None else "N/A"
                stance = "CONTRARIAN FADE OF PUBLIC" if (pk_delta or 0) >= 20 else ("RIDING PUBLIC CROWD" if (pk_delta or 0) <= -20 else "BALANCED")
                lines.append(
                    f"- **Pikkit Pre-Game Prop Crowd Split**: `OVER {pk_o_pct:.1f}%` (`{pk_o or 0}` slips) vs "
                    f"`UNDER {pk_u_pct:.1f}%` (`{pk_u or 0}` slips) | Total Tracked Slips: `{pk_tot or 0}` "
                    f"(Pikkit Line: `{pk_line}`, Odds O/U: `{pk_o_am}/{pk_u_am}`)"
                )
                lines.append(f"- **Pick vs. Crowd Popularity Delta**: `{delta_str}` ({stance})")
                golden_est = estimate_golden_prop_ability(
                    direction=eff_dir,
                    over_pct=pk_o_pct,
                    total_picks=pk_tot,
                    over_picks=pk_o,
                    under_picks=pk_u,
                    over_odds_am=pk_o_am,
                    under_odds_am=pk_u_am,
                    game_date=g_date,
                    score_50_50=s50,
                    score_openai=s_oai,
                    score_claude=s_cld,
                    sport=sport,
                )
                if golden_est:
                    lines.append(f"- **Golden Prop Trajectory (`#goldmine-props`)**: `{golden_est['plain_text']}`")
            if dk_line is not None or dk_diff is not None or dk_edge is not None:
                lines.append(
                    f"- **DraftKings Prop Line & Differential**: DK Line `{dk_line if dk_line is not None else p_line}` "
                    f"(`{dk_odds if dk_odds is not None else 'N/A'}`) vs Market Consensus `{dk_cons if dk_cons is not None else 'N/A'}` | "
                    f"DK Line Cushion: `{f'{dk_diff:+.2f}' if dk_diff is not None else '0.0'}` | "
                    f"DK Edge %: `{f'{dk_edge:+.1f}%' if dk_edge is not None else 'N/A'}`"
                )
        else:
            lines.append(
                f"- **Parsed Prop Target**: `{parsed.get('player_name')}` — `{parsed.get('direction')}` "
                f"`{parsed.get('line_value')}` `{parsed.get('stat_type')}`"
            )

        lines.extend([
            "- **Calibration Guidance for OpenAI & Claude (26,707-Prop Empirical Backtest)**:",
            "  - Retail bettors bet player prop OVERS ~78% of the time; raw capper prop OVERS hit only 45.3% (-10.6% ROI), whereas contrarian/AI-verified UNDERS (`0.50*OpenAI + 0.50*Claude >= 7.0`) hit **64.0% (+20.4% ROI)**.",
            "  - Pay strict attention to usage/minutes ceiling, blowout/rotation risk, defensive matchup, pace, injury absences, and whether DraftKings' prop line is shaded high due to public Over liability or hanging an off-market cushion.",
        ])
        return "\n".join(lines) + "\n"
    except Exception:
        return ""
