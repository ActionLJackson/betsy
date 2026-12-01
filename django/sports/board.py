import math
import os
import re
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db import connection, transaction
from django.utils import timezone


SPORT_CHOICES = [
    "ALL",
    "MLB",
    "NBA",
    "EUR",
    "NHL",
    "NFL",
    "CFB",
    "CBB",
    "XFB",
    "SOC",
    "TEN",
    "UFC",
    "WNBA",
    "WOR",
    "SNB",
]

SORT_CHOICES = [
    ("stars_aligned", "Most Stars Aligned (Composite Score, Side+ML, Side+Total)"),
    ("spread", "Sharpest: Side (Spread)"),
    ("moneyline", "Sharpest: ML (Moneyline)"),
    ("total", "Sharpest: Total"),
    ("team_total", "Sharpest: Team Total"),
    ("total_combined", "Sharpest: Team Total (Combined)"),
    ("ai_single", "Highest Single AI Model Score"),
    ("ai_top3", "Highest Average Top-3 R AI Score"),
    ("ai_fades", "Best AI Fades (< 3.5)"),
    ("starting_soon", "Starting Soon"),
    ("individual_gap", "Top signals (Largest gap)"),
    ("per_source", "Best values (Unanimous + 7+ AI + Health + RLM)"),
    ("vsin_count", "Strong VSiN support"),
    ("fdb", "Fading Degen Boost (FDB)"),
    ("health", "Team health gap (NFL & NBA)"),
    ("time", "Game time"),
    ("ai_score", "Highest AI score"),
    ("sides", "Largest combined side gap"),
    ("cash_majority", "Combined cash majority vs 50%"),
]

MIN_SOURCE_CHOICES = [1, 2, 3, 4]
DEFAULT_MIN_SOURCES = 2
MAJOR_SPORTS = {"WNBA", "NBA", "CBB", "NHL", "MLB", "NFL", "CFB", "UFC", "MLS", "XFB"}

MARKET_PICK_OPTIONS = {
    "spread": ("away", "home"),
    "moneyline": ("away", "home"),
    "total": ("over", "under"),
    "team_total": ("away_over", "away_under", "home_over", "home_under", "away", "home", "over", "under"),
    "tt": ("away_over", "away_under", "home_over", "home_under", "away", "home", "over", "under"),
}

PICK_LABELS = {
    "away": "Away",
    "home": "Home",
    "over": "Over",
    "under": "Under",
    "pass": "Pass",
    "away_over": "Away Over",
    "away_under": "Away Under",
    "home_over": "Home Over",
    "home_under": "Home Under",
}

MARKET_SPECS = [
    {
        "key": "spread",
        "label": "Spread",
        "line_fields": ("close_spread_pk", "line_spread_dk", "line_spread_jc", "close"),
        "juice_fields": ("juice_spread", "juice_spread_dk", "juice_spread_mgm"),
        "live_line_field": "live_spread",
        "live_juice_field": "live_spread_juice",
        "sources": [
            ("dk", "DK", "tickets_dk", "cash_dk", False),
            ("circa", "Circa", "tickets_circa", "cash_circa", False),
            ("pikkit", "Pikkit", "tickets_pk", "cash_pk", True),
            ("jc", "Syndicate 2", "tickets_jc", "cash_jc", True),
            ("action", "Action", "tickets_a", "cash_a", False),
            ("sbd", "SBD", "tickets_sbd", "cash_sbd", False),
            ("pp", "PlayerProps", "tickets_pp", "cash_pp", False),
            ("covers", "Covers", "tickets_covers", "top10_covers", False),
        ],
    },
    {
        "key": "moneyline",
        "label": "Moneyline",
        "line_fields": ("close_ml_pk", "line_moneyline_dk", "line_moneyline_jc", "close_ml"),
        "juice_fields": ("juice_moneyline", "juice_moneyline_mgm"),
        "live_line_field": "live_moneyline",
        "live_juice_field": "live_moneyline",
        "sources": [
            ("dk", "DK", "tickets_dk_ml", "cash_dk_ml", False),
            ("circa", "Circa", "tickets_circa_ml", "cash_circa_ml", False),
            ("pikkit", "Pikkit", "tickets_pk_ml", "cash_pk_ml", True),
            ("jc", "Syndicate 2", "tickets_jc_ml", "cash_jc_ml", True),
            ("action", "Action", "tickets_a_ml", "cash_a_ml", False),
            ("sbd", "SBD", "tickets_sbd_ml", "cash_sbd_ml", False),
            ("pp", "PlayerProps", "tickets_pp_ml", "cash_pp_ml", False),
            ("covers", "Covers", "tickets_covers_ml", "top10_covers_ml", False),
        ],
    },
    {
        "key": "total",
        "label": "Total",
        "cash_minus_tickets": True,
        "line_fields": ("close_total_pk", "line_total_dk", "line_total_jc", "close_t", "total"),
        "juice_fields": ("juice_total", "juice_total_dk", "juice_total_mgm"),
        "live_line_field": "live_total",
        "live_juice_field": "live_total_juice",
        "sources": [
            ("dk", "DK", "tickets_dk_t", "cash_dk_t", False),
            ("circa", "Circa", "tickets_circa_t", "cash_circa_t", False),
            ("pikkit", "Pikkit", "tickets_pk_t", "cash_pk_t", False),
            ("jc", "Syndicate 2", "tickets_jc_t", "cash_jc_t", False),
            ("action", "Action", "tickets_a_t", "cash_a_t", False),
            ("sbd", "SBD", "tickets_sbd_t", "cash_sbd_t", False),
            ("pp", "PlayerProps", "tickets_pp_t", "cash_pp_t", False),
            ("covers", "Covers", "tickets_covers_t", "top10_covers_t", False),
        ],
    },
]


BOARD_SQL = """
    SELECT
        d.id,
        d.date,
        d.sport,
        d.away_team,
        d.home_team,
        d.rot,
        d.dk_id,
        d.pk_id,
        d.close,
        d.close_ml,
        d.close_t,
        d.total,
        d.wager_sum,
        d.wager_sum_ml,
        d.raw_tix_sum,
        d.tickets,
        d.cash,
        d.tickets_pg_ml,
        d.cash_pg_ml,
        d.tickets_t,
        d.cash_t,
        d.tickets_dk,
        d.cash_dk,
        d.tickets_dk_ml,
        d.cash_dk_ml,
        d.tickets_dk_t,
        d.cash_dk_t,
        d.tickets_circa,
        d.cash_circa,
        d.tickets_circa_ml,
        d.cash_circa_ml,
        d.tickets_circa_t,
        d.cash_circa_t,
        d.tickets_mgm,
        d.cash_mgm,
        d.tickets_mgm_ml,
        d.cash_mgm_ml,
        d.tickets_mgm_t,
        d.cash_mgm_t,
        d.line_spread_mgm,
        d.line_total_mgm,
        d.line_moneyline_mgm,
        d.juice_spread,
        d.juice_spread_mgm,
        d.juice_spread_dk,
        d.juice_total,
        d.juice_total_mgm,
        d.juice_total_dk,
        d.juice_moneyline,
        d.juice_moneyline_mgm,
        d.live_spread,
        d.live_spread_juice,
        d.live_total,
        d.live_total_juice,
        d.live_moneyline,
        d.live_odds_book,
        d.live_odds_updated_at,
        d.tickets_pk,
        d.cash_pk,
        d.tickets_pk_ml,
        d.cash_pk_ml,
        d.tickets_pk_t,
        d.cash_pk_t,
        d.jc_id,
        d.tickets_jc,
        d.cash_jc,
        d.tickets_jc_ml,
        d.cash_jc_ml,
        d.tickets_jc_t,
        d.cash_jc_t,
        d.total_wagered_jc,
        d.best_pct_jc,
        d.worst_pct_jc,
        d.sharpmush_jc,
        d.best_pct_jc_ml,
        d.worst_pct_jc_ml,
        d.sharpmush_jc_ml,
        d.best_pct_jc_t,
        d.worst_pct_jc_t,
        d.sharpmush_jc_t,
        d.line_spread_jc,
        d.line_total_jc,
        d.line_moneyline_jc,
        d.tickets_sbd,
        d.cash_sbd,
        d.tickets_sbd_ml,
        d.cash_sbd_ml,
        d.tickets_sbd_t,
        d.cash_sbd_t,
        d.tickets_pp,
        d.cash_pp,
        d.tickets_pp_ml,
        d.cash_pp_ml,
        d.tickets_pp_t,
        d.cash_pp_t,
        d.action_id,
        d.tickets_a,
        d.cash_a,
        d.gap_a,
        d.tickets_a_ml,
        d.cash_a_ml,
        d.tickets_a_t,
        d.cash_a_t,
        d.tickets_covers,
        d.top10_covers,
        d.tickets_covers_ml,
        d.top10_covers_ml,
        d.tickets_covers_t,
        d.top10_covers_t,
        d.picks_covers,
        d.picks_covers_ml,
        d.picks_covers_t,
        d.top10_picks_covers,
        d.top10_picks_covers_ml,
        d.top10_picks_covers_t,
        d.total_wagered_pk,
        d.num_bets_pk,
        d.lm_spread_change_pk,
        d.lm_total_change_pk,
        d.lm_ml_change_pk,
        d.close_spread_pk,
        d.close_total_pk,
        d.close_ml_pk,
        d.line_spread_dk,
        d.line_total_dk,
        d.line_moneyline_dk,
        d.is_final,
        d.is_overtime,
        d.is_neutral_site,
        d.away_score,
        d.home_score,
        d.away_reg_score,
        d.home_reg_score,
        d.cover,
        d.cover_ml,
        d.cover_t
    FROM sports.data d
    WHERE d.date::date = %s::date
      AND (
        d.dk_id IS NOT NULL
        OR d.pk_id IS NOT NULL
        OR d.jc_id IS NOT NULL
        OR d.tickets_dk IS NOT NULL
        OR d.tickets_dk_t IS NOT NULL
        OR d.tickets_dk_ml IS NOT NULL
        OR d.tickets_pk IS NOT NULL
        OR d.tickets_pk_t IS NOT NULL
        OR d.tickets_pk_ml IS NOT NULL
        OR d.tickets_jc IS NOT NULL
        OR d.sharpmush_jc IS NOT NULL
        OR d.tickets_covers IS NOT NULL
        OR d.tickets_covers_t IS NOT NULL
        OR d.tickets_covers_ml IS NOT NULL
        OR d.action_id IS NOT NULL
        OR d.tickets_a IS NOT NULL
        OR d.tickets_a_t IS NOT NULL
        OR d.tickets_a_ml IS NOT NULL
        OR d.id IN (SELECT sports_data_id FROM sports.health_grades_gametime UNION SELECT sports_data_id FROM sports.health_grades)
        OR d.date::date >= CURRENT_DATE
      )
      AND UPPER(d.sport) NOT IN ('BOX', 'BOXING', 'CBASE')
      {sport_filter}
    ORDER BY left(d.sport, 3), d.date, d.away_team, d.home_team
"""


BOARD_RANGE_SQL = """
    SELECT
        d.id,
        d.date,
        d.sport,
        d.away_team,
        d.home_team,
        d.rot,
        d.dk_id,
        d.pk_id,
        d.close,
        d.close_ml,
        d.close_t,
        d.total,
        d.wager_sum,
        d.wager_sum_ml,
        d.raw_tix_sum,
        d.tickets,
        d.cash,
        d.tickets_pg_ml,
        d.cash_pg_ml,
        d.tickets_t,
        d.cash_t,
        d.tickets_dk,
        d.cash_dk,
        d.tickets_dk_ml,
        d.cash_dk_ml,
        d.tickets_dk_t,
        d.cash_dk_t,
        d.tickets_circa,
        d.cash_circa,
        d.tickets_circa_ml,
        d.cash_circa_ml,
        d.tickets_circa_t,
        d.cash_circa_t,
        d.tickets_mgm,
        d.cash_mgm,
        d.tickets_mgm_ml,
        d.cash_mgm_ml,
        d.tickets_mgm_t,
        d.cash_mgm_t,
        d.line_spread_mgm,
        d.line_total_mgm,
        d.line_moneyline_mgm,
        d.juice_spread,
        d.juice_spread_mgm,
        d.juice_spread_dk,
        d.juice_total,
        d.juice_total_mgm,
        d.juice_total_dk,
        d.juice_moneyline,
        d.juice_moneyline_mgm,
        d.live_spread,
        d.live_spread_juice,
        d.live_total,
        d.live_total_juice,
        d.live_moneyline,
        d.live_odds_book,
        d.live_odds_updated_at,
        d.tickets_pk,
        d.cash_pk,
        d.tickets_pk_ml,
        d.cash_pk_ml,
        d.tickets_pk_t,
        d.cash_pk_t,
        d.jc_id,
        d.tickets_jc,
        d.cash_jc,
        d.tickets_jc_ml,
        d.cash_jc_ml,
        d.tickets_jc_t,
        d.cash_jc_t,
        d.total_wagered_jc,
        d.best_pct_jc,
        d.worst_pct_jc,
        d.sharpmush_jc,
        d.best_pct_jc_ml,
        d.worst_pct_jc_ml,
        d.sharpmush_jc_ml,
        d.best_pct_jc_t,
        d.worst_pct_jc_t,
        d.sharpmush_jc_t,
        d.line_spread_jc,
        d.line_total_jc,
        d.line_moneyline_jc,
        d.tickets_sbd,
        d.cash_sbd,
        d.tickets_sbd_ml,
        d.cash_sbd_ml,
        d.tickets_sbd_t,
        d.cash_sbd_t,
        d.tickets_pp,
        d.cash_pp,
        d.tickets_pp_ml,
        d.cash_pp_ml,
        d.tickets_pp_t,
        d.cash_pp_t,
        d.action_id,
        d.tickets_a,
        d.cash_a,
        d.gap_a,
        d.tickets_a_ml,
        d.cash_a_ml,
        d.tickets_a_t,
        d.cash_a_t,
        d.tickets_covers,
        d.top10_covers,
        d.tickets_covers_ml,
        d.top10_covers_ml,
        d.tickets_covers_t,
        d.top10_covers_t,
        d.picks_covers,
        d.picks_covers_ml,
        d.picks_covers_t,
        d.top10_picks_covers,
        d.top10_picks_covers_ml,
        d.top10_picks_covers_t,
        d.total_wagered_pk,
        d.num_bets_pk,
        d.lm_spread_change_pk,
        d.lm_total_change_pk,
        d.lm_ml_change_pk,
        d.close_spread_pk,
        d.close_total_pk,
        d.close_ml_pk,
        d.line_spread_dk,
        d.line_total_dk,
        d.line_moneyline_dk,
        d.is_final,
        d.is_overtime,
        d.is_neutral_site,
        d.away_score,
        d.home_score,
        d.away_reg_score,
        d.home_reg_score,
        d.cover,
        d.cover_ml,
        d.cover_t
    FROM sports.data d
    WHERE d.date::date >= %s::date AND d.date::date <= %s::date
      AND (
        d.dk_id IS NOT NULL
        OR d.pk_id IS NOT NULL
        OR d.jc_id IS NOT NULL
        OR d.tickets_dk IS NOT NULL
        OR d.tickets_dk_t IS NOT NULL
        OR d.tickets_dk_ml IS NOT NULL
        OR d.tickets_pk IS NOT NULL
        OR d.tickets_pk_t IS NOT NULL
        OR d.tickets_pk_ml IS NOT NULL
        OR d.tickets_jc IS NOT NULL
        OR d.sharpmush_jc IS NOT NULL
        OR d.tickets_covers IS NOT NULL
        OR d.tickets_covers_t IS NOT NULL
        OR d.tickets_covers_ml IS NOT NULL
        OR d.action_id IS NOT NULL
        OR d.tickets_a IS NOT NULL
        OR d.tickets_a_t IS NOT NULL
        OR d.tickets_a_ml IS NOT NULL
        OR d.id IN (SELECT sports_data_id FROM sports.health_grades_gametime UNION SELECT sports_data_id FROM sports.health_grades)
        OR d.date::date >= CURRENT_DATE
      )
      AND UPPER(d.sport) NOT IN ('BOX', 'BOXING', 'CBASE')
      {sport_filter}
    ORDER BY d.date DESC, left(d.sport, 3), d.away_team, d.home_team
"""


BOARD_MULTI_DATE_SQL = """
    SELECT
        d.id,
        d.date,
        d.sport,
        d.away_team,
        d.home_team,
        d.rot,
        d.dk_id,
        d.pk_id,
        d.close,
        d.close_ml,
        d.close_t,
        d.total,
        d.wager_sum,
        d.wager_sum_ml,
        d.raw_tix_sum,
        d.tickets,
        d.cash,
        d.tickets_pg_ml,
        d.cash_pg_ml,
        d.tickets_t,
        d.cash_t,
        d.tickets_dk,
        d.cash_dk,
        d.tickets_dk_ml,
        d.cash_dk_ml,
        d.tickets_dk_t,
        d.cash_dk_t,
        d.tickets_circa,
        d.cash_circa,
        d.tickets_circa_ml,
        d.cash_circa_ml,
        d.tickets_circa_t,
        d.cash_circa_t,
        d.tickets_mgm,
        d.cash_mgm,
        d.tickets_mgm_ml,
        d.cash_mgm_ml,
        d.tickets_mgm_t,
        d.cash_mgm_t,
        d.line_spread_mgm,
        d.line_total_mgm,
        d.line_moneyline_mgm,
        d.juice_spread,
        d.juice_spread_mgm,
        d.juice_spread_dk,
        d.juice_total,
        d.juice_total_mgm,
        d.juice_total_dk,
        d.juice_moneyline,
        d.juice_moneyline_mgm,
        d.live_spread,
        d.live_spread_juice,
        d.live_total,
        d.live_total_juice,
        d.live_moneyline,
        d.live_odds_book,
        d.live_odds_updated_at,
        d.tickets_pk,
        d.cash_pk,
        d.tickets_pk_ml,
        d.cash_pk_ml,
        d.tickets_pk_t,
        d.cash_pk_t,
        d.jc_id,
        d.tickets_jc,
        d.cash_jc,
        d.tickets_jc_ml,
        d.cash_jc_ml,
        d.tickets_jc_t,
        d.cash_jc_t,
        d.total_wagered_jc,
        d.best_pct_jc,
        d.worst_pct_jc,
        d.sharpmush_jc,
        d.best_pct_jc_ml,
        d.worst_pct_jc_ml,
        d.sharpmush_jc_ml,
        d.best_pct_jc_t,
        d.worst_pct_jc_t,
        d.sharpmush_jc_t,
        d.line_spread_jc,
        d.line_total_jc,
        d.line_moneyline_jc,
        d.tickets_sbd,
        d.cash_sbd,
        d.tickets_sbd_ml,
        d.cash_sbd_ml,
        d.tickets_sbd_t,
        d.cash_sbd_t,
        d.tickets_pp,
        d.cash_pp,
        d.tickets_pp_ml,
        d.cash_pp_ml,
        d.tickets_pp_t,
        d.cash_pp_t,
        d.action_id,
        d.tickets_a,
        d.cash_a,
        d.gap_a,
        d.tickets_a_ml,
        d.cash_a_ml,
        d.tickets_a_t,
        d.cash_a_t,
        d.tickets_covers,
        d.top10_covers,
        d.tickets_covers_ml,
        d.top10_covers_ml,
        d.tickets_covers_t,
        d.top10_covers_t,
        d.picks_covers,
        d.picks_covers_ml,
        d.picks_covers_t,
        d.top10_picks_covers,
        d.top10_picks_covers_ml,
        d.top10_picks_covers_t,
        d.total_wagered_pk,
        d.num_bets_pk,
        d.lm_spread_change_pk,
        d.lm_total_change_pk,
        d.lm_ml_change_pk,
        d.close_spread_pk,
        d.close_total_pk,
        d.close_ml_pk,
        d.line_spread_dk,
        d.line_total_dk,
        d.line_moneyline_dk,
        d.is_final,
        d.is_overtime,
        d.is_neutral_site,
        d.away_score,
        d.home_score,
        d.away_reg_score,
        d.home_reg_score,
        d.cover,
        d.cover_ml,
        d.cover_t
    FROM sports.data d
    WHERE d.date::date = ANY(%s::date[])
      AND (
        d.dk_id IS NOT NULL
        OR d.pk_id IS NOT NULL
        OR d.jc_id IS NOT NULL
        OR d.tickets_dk IS NOT NULL
        OR d.tickets_dk_t IS NOT NULL
        OR d.tickets_dk_ml IS NOT NULL
        OR d.tickets_pk IS NOT NULL
        OR d.tickets_pk_t IS NOT NULL
        OR d.tickets_pk_ml IS NOT NULL
        OR d.tickets_jc IS NOT NULL
        OR d.sharpmush_jc IS NOT NULL
        OR d.tickets_covers IS NOT NULL
        OR d.tickets_covers_t IS NOT NULL
        OR d.tickets_covers_ml IS NOT NULL
        OR d.action_id IS NOT NULL
        OR d.tickets_a IS NOT NULL
        OR d.tickets_a_t IS NOT NULL
        OR d.tickets_a_ml IS NOT NULL
        OR d.id IN (SELECT sports_data_id FROM sports.health_grades_gametime UNION SELECT sports_data_id FROM sports.health_grades)
        OR d.date::date >= CURRENT_DATE
      )
      AND UPPER(d.sport) NOT IN ('BOX', 'BOXING', 'CBASE')
      {sport_filter}
    ORDER BY d.date, left(d.sport, 3), d.away_team, d.home_team
"""


def get_nfl_week_dates(dt=None):
    """
    Returns (week_num, thu_date, sun_date, mon_date) for the active NFL week for a given date (defaults to today).
    NFL week runs from Tuesday morning through the following Monday night.
    """
    if dt is None:
        dt = date.today()
    elif isinstance(dt, datetime):
        dt = dt.date()
    # Labor Day is the first Monday in September of this NFL season
    season_year = dt.year if dt.month >= 8 else dt.year - 1
    d_sept1 = date(season_year, 9, 1)
    days_to_monday = (0 - d_sept1.weekday()) % 7
    labor_day = d_sept1 + timedelta(days=days_to_monday)

    if dt <= labor_day + timedelta(days=7):
        week_num = 1
    else:
        diff = (dt - labor_day).days
        week_num = min(1 + ((diff - 1) // 7), 18)

    thu_date = labor_day + timedelta(days=3 + 7 * (week_num - 1))
    sun_date = labor_day + timedelta(days=6 + 7 * (week_num - 1))
    mon_date = sun_date + timedelta(days=1)
    return week_num, thu_date, sun_date, mon_date


def parse_board_date(value):
    if not value:
        return date.today()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return date.today()


_TEAM_ALIAS_MEMO = {"ts": 0.0, "map": {}}
_LAST_PARTITION_CHECK_DAY = {"day": None}


def get_team_alias_map():
    import time as _time
    now_ts = _time.time()
    if (now_ts - _TEAM_ALIAS_MEMO["ts"]) < 600.0 and _TEAM_ALIAS_MEMO["map"]:
        return _TEAM_ALIAS_MEMO["map"]
    mapping = {}
    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("SELECT sport, team_key, full_display, search_aliases FROM sports.team_search_aliases;")
            for sp, tkey, disp, al in cur.fetchall():
                mapping[(sp, tkey)] = (disp or "", al or "")
        _TEAM_ALIAS_MEMO["ts"] = now_ts
        _TEAM_ALIAS_MEMO["map"] = mapping
    except Exception:
        pass
    return mapping


def attach_team_search_aliases(board_rows):
    if not board_rows:
        return
    amap = get_team_alias_map()
    for r in board_rows:
        sp = (r.get("sport_prefix") or r.get("sport") or "").strip().upper()
        away_raw = (r.get("away_team") or "").strip()
        home_raw = (r.get("home_team") or "").strip()
        a_disp, a_al = amap.get((sp, away_raw.lower()), (away_raw, ""))
        h_disp, h_al = amap.get((sp, home_raw.lower()), (home_raw, ""))
        r["away_display"] = a_disp or away_raw
        r["home_display"] = h_disp or home_raw
        r["team_search_blob"] = f"{sp} {away_raw} {a_disp} {a_al} {home_raw} {h_disp} {h_al} {r.get('rot') or ''}".lower()


def search_active_week_games(query_str="", sport="ALL", limit=25, include_finished=False):
    """
    Searches the weekly range-partitioned `sports.active_search_board` table across Home and Road
    team names, cities, mascots, school aliases, and fuzzy pg_trgm trigram matches within the
    active ~1-week window (yesterday through +8 days).
    """
    today_iso = date.today().isoformat()
    if _LAST_PARTITION_CHECK_DAY["day"] != today_iso:
        _LAST_PARTITION_CHECK_DAY["day"] = today_iso
        try:
            with connection.cursor() as cur:
                cur.execute("SELECT EXISTS (SELECT 1 FROM pg_subscription WHERE subenabled = TRUE);")
                is_sub = bool((cur.fetchone() or [False])[0])
                if not is_sub:
                    cur.execute("SELECT sports.ensure_active_search_partitions();")
        except Exception:
            pass

    q_clean = re.sub(r"[^a-z0-9\s]+", " ", (query_str or "").lower()).strip()
    tokens = [t for t in q_clean.split() if t and t not in ("at", "vs", "v")]
    norm_sport = (sport or "ALL").strip().upper()
    limit = max(1, min(100, int(limit or 25)))

    where_parts = [
        "game_date >= (CURRENT_DATE - INTERVAL '1 day')",
        "game_date <  (CURRENT_DATE + INTERVAL '8 days')",
    ]
    params = []

    if not include_finished:
        where_parts.append("is_final IS NOT TRUE")

    if norm_sport and norm_sport != "ALL":
        where_parts.append("LEFT(sport, 3) = %s")
        params.append(norm_sport[:3])

    if not tokens:
        sql = f"""
            SELECT
                game_id, sport, game_date, away_team, home_team,
                away_display, home_display, rot, is_final,
                'both' AS matched_side,
                1.0 AS score_val
            FROM sports.active_search_board
            WHERE {' AND '.join(where_parts)}
            ORDER BY
                CASE WHEN game_date::date = CURRENT_DATE THEN 0 ELSE 1 END,
                sport_rank ASC,
                game_date ASC
            LIMIT %s;
        """
        params.append(limit)
    else:
        # Build token AND clause using GIN-indexed LIKE + pg_trgm word_similarity fallback for typos (>=3 chars)
        token_clauses = []
        for tok in tokens:
            like_pat = f"%{tok}%"
            if len(tok) >= 4:
                token_clauses.append(
                    "(combined_search LIKE %s OR public.word_similarity(%s, away_search) >= 0.42 OR public.word_similarity(%s, home_search) >= 0.42)"
                )
                params.extend([like_pat, tok, tok])
            else:
                token_clauses.append("(combined_search LIKE %s)")
                params.append(like_pat)

        where_parts.append("(" + " AND ".join(token_clauses) + ")")

        first_tok = tokens[0]
        first_like = f"%{first_tok}%"
        first_prefix = f"{first_tok}%"
        sql = f"""
            SELECT
                game_id, sport, game_date, away_team, home_team,
                away_display, home_display, rot, is_final,
                CASE
                    WHEN (away_search LIKE %s OR public.word_similarity(%s, away_search) >= 0.42)
                     AND (home_search LIKE %s OR public.word_similarity(%s, home_search) >= 0.42)
                        THEN 'both'
                    WHEN (away_search LIKE %s OR public.word_similarity(%s, away_search) >= 0.42)
                        THEN 'road'
                    ELSE 'home'
                END AS matched_side,
                (
                    CASE
                        WHEN LOWER(away_team) = %s OR LOWER(home_team) = %s
                          OR LOWER(away_display) = %s OR LOWER(home_display) = %s THEN 100.0
                        WHEN LOWER(away_team) LIKE %s OR LOWER(home_team) LIKE %s
                          OR LOWER(away_display) LIKE %s OR LOWER(home_display) LIKE %s THEN 85.0
                        WHEN away_search LIKE %s OR home_search LIKE %s THEN 70.0
                        ELSE 40.0
                    END
                    + GREATEST(
                        public.word_similarity(%s, away_search),
                        public.word_similarity(%s, home_search)
                    ) * 20.0
                ) AS score_val
            FROM sports.active_search_board
            WHERE {' AND '.join(where_parts)}
            ORDER BY
                is_final ASC,
                score_val DESC,
                sport_rank ASC,
                CASE WHEN game_date::date = CURRENT_DATE THEN 0 ELSE 1 END,
                game_date ASC
            LIMIT %s;
        """
        score_params = [
            first_like, first_tok, first_like, first_tok,
            first_like, first_tok,
            q_clean, q_clean, q_clean, q_clean,
            first_prefix, first_prefix, first_prefix, first_prefix,
            first_like, first_like,
            q_clean, q_clean,
        ]
        params = score_params + params + [limit]

    results = []
    today_d = date.today()
    tomorrow_d = today_d + timedelta(days=1)
    with connection.cursor() as cur:
        cur.execute(sql, params)
        for gid, sp, gdt, away, home, away_disp, home_disp, rot, is_fin, m_side, sc in cur.fetchall():
            d_obj = gdt.date() if isinstance(gdt, datetime) else gdt
            date_iso = d_obj.isoformat() if d_obj else ""
            date_lbl = gdt.strftime("%a %b %d") if gdt else ""
            if d_obj == today_d:
                bucket = "Today"
            elif d_obj == tomorrow_d:
                bucket = "Tomorrow"
            elif sp == "NFL" and gdt and gdt.weekday() == 6:
                bucket = f"NFL Sun {gdt.strftime('%b %d')}"
            elif sp == "CFB" and gdt and gdt.weekday() == 5:
                bucket = f"CFB Sat {gdt.strftime('%b %d')}"
            else:
                bucket = date_lbl
            time_lbl = ""
            if isinstance(gdt, datetime) and not (gdt.hour == 0 and gdt.minute == 0):
                time_lbl = gdt.strftime("%I:%M %p").lstrip("0")
            results.append({
                "id": int(gid),
                "sport": sp or "",
                "date_iso": date_iso,
                "date_label": date_lbl,
                "time_label": time_lbl,
                "bucket_label": bucket,
                "away_team": away or "",
                "home_team": home or "",
                "away_display": away_disp or away or "",
                "home_display": home_disp or home or "",
                "rot": int(rot) if rot is not None else None,
                "is_final": bool(is_fin),
                "matched_side": m_side or "both",
            })
    return results


def fetch_board_rows(board_date=None, sport="ALL", is_historical=False, start_date=None, end_date=None, ai_model="moe", board_dates=None, game_ids=None):
    sport = (sport or "ALL").upper()
    if board_dates is None and isinstance(board_date, (list, tuple, set)):
        board_dates = list(board_date)

    if game_ids is not None:
        clean_ids = [int(x) for x in game_ids if x is not None]
        if not clean_ids:
            return []
        params = [clean_ids]
        sport_filter = ""
        if sport != "ALL":
            sport_filter = "AND left(d.sport, 3) = %s"
            params.append(sport[:3])
        sql = BOARD_MULTI_DATE_SQL.replace("WHERE d.date::date = ANY(%s::date[])", "WHERE d.id = ANY(%s::int[])").format(sport_filter=sport_filter)
    elif is_historical and start_date and end_date:
        params = [start_date, end_date]
        sport_filter = ""
        if sport != "ALL":
            sport_filter = "AND left(d.sport, 3) = %s"
            params.append(sport[:3])
        sql = BOARD_RANGE_SQL.format(sport_filter=sport_filter)
    elif board_dates:
        if isinstance(board_dates, (date, datetime, str)):
            board_dates = [board_dates]
        date_strs = [d.isoformat() if hasattr(d, 'isoformat') else str(d) for d in board_dates]
        params = [date_strs]
        sport_filter = ""
        if sport != "ALL":
            sport_filter = "AND left(d.sport, 3) = %s"
            params.append(sport[:3])
        sql = BOARD_MULTI_DATE_SQL.format(sport_filter=sport_filter)
    else:
        board_date = board_date or date.today()
        params = [board_date]
        sport_filter = ""
        if sport != "ALL":
            sport_filter = "AND left(d.sport, 3) = %s"
            params.append(sport[:3])
        sql = BOARD_SQL.format(sport_filter=sport_filter)

    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        columns = [col[0] for col in cursor.description]
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
    board_rows = [normalize_board_row(row) for row in rows]
    board_rows = [r for r in board_rows if (r.get("sport_prefix") or "").upper() not in ("BOX", "BOXING", "CBASE")]
    if is_historical:
        has_future_dates = (start_date and start_date >= date.today()) or (board_dates and any((d.date() if isinstance(d, datetime) else d) >= date.today() if isinstance(d, (date, datetime)) else str(d) >= date.today().isoformat() for d in board_dates))
        if not has_future_dates:
            board_rows = [r for r in board_rows if r.get("is_final")]
    elif game_ids is None:
        board_rows = [r for r in board_rows if not r.get("is_final")]
    attach_team_search_aliases(board_rows)
    attach_vsin_picks(board_rows, model_type=ai_model)
    apply_vsin_consensus(board_rows)
    attach_health_grades(board_rows)
    attach_covers_telemetry(board_rows)
    return board_rows


def clean_vsin_pick_text(text):
    if not text:
        return ""
    from .vsin import strip_markdown_links
    return strip_markdown_links(text)


def norm_person_name_list(name):
    if not name:
        return []
    nfkd = unicodedata.normalize('NFKD', re.sub(r'\[.*?\]|\(.*?\)', '', name))
    clean = ''.join([c for c in nfkd if not unicodedata.combining(c)])
    return [w.lower() for w in re.findall(r'[A-Za-z0-9]+', clean) if len(w) >= 2]


def match_person_names(n1, n2):
    w1, w2 = norm_person_name_list(n1), norm_person_name_list(n2)
    if not w1 or not w2:
        return False
    if w1 == w2:
        return True
    if w1[-1] == w2[-1]:
        if len(w1) == 1 or len(w2) == 1 or w1[0][0] == w2[0][0]:
            return True
    s1, s2 = set(w1), set(w2)
    return bool(s1 and s2 and (s1.issubset(s2) or s2.issubset(s1)))


def resolve_pick_score(avg_score, sc_openai, sc_gemini, sc_claude, sc_ai, model_type="moe"):
    if model_type == "openai":
        return sc_openai if sc_openai is not None else avg_score
    elif model_type == "gemini":
        return sc_gemini if sc_gemini is not None else avg_score
    elif model_type in ("oss", "gpt_oss"):
        return sc_ai if sc_ai is not None else avg_score
    elif model_type == "claude":
        return sc_claude if sc_claude is not None else avg_score
    return avg_score


def is_total_or_prop_vsin_pick(text, is_prop_db=False):
    if not text:
        return False
    txt = text.upper()
    if "OVER" in txt or "UNDER" in txt:
        return True
    if re.search(r"\b(TT|TEAM TOTAL|TOTALS?)\b", txt):
        return True
    prop_stat_keywords = [
        "STRIKEOUTS", "REBOUNDS", "ASSISTS", "POINTS", "OUTS", "H+R+RBI", "TOTAL BASES",
        "EARNED RUNS", "HOME RUNS", "ANYTIME TOUCHDOWN", "PASSING YARDS", "RUSHING YARDS",
        "RECEIVING YARDS", "TOUCHDOWNS", "TD", "TDS", "GOALS", "SAVES", "SHOTS", "CLEAN SHEET"
    ]
    for kw in prop_stat_keywords:
        if re.search(r"\b" + re.escape(kw) + r"\b", txt) or f"[{kw}]" in txt:
            return True
    if re.search(r"\([+-]\d+(?:\.\d+)?\)", txt) or "MONEYLINE" in txt or " ML" in txt or "RUN LINE" in txt or "PUCK LINE" in txt:
        return False
    return bool(is_prop_db)


def is_season_future_prop(text):
    """
    Returns True if the pick text represents a long-term season future, award,
    win total, or season-scale statistical prop (e.g. passing yards >= 500, rushing/rec >= 250),
    preventing it from improperly attaching to a single game card.
    """
    if not text:
        return False
    txt = text.upper()

    # 1. Season / championship / awards keywords (carefully avoiding soccer leagues like England Championship)
    season_keywords = [
        r'\bREGULAR SEASON\b',
        r'\bSEASON WINS?\b',
        r'\bWIN TOTAL\b',
        r'\bWINS TOTAL\b',
        r'\bSUPER BOWL\b',
        r'\bTO WIN THE SUPER BOWL\b',
        r'\bTO MAKE THE PLAYOFFS\b',
        r'\bTO MISS THE PLAYOFFS\b',
        r'\bMAKE PLAYOFFS\b',
        r'\bMISS PLAYOFFS\b',
        r'\bCONFERENCE CHAMPION(?:SHIP)?\b',
        r'\bDIVISION WINNER\b',
        r'\bDIVISION CHAMPION\b',
        r'\bROOKIE OF THE YEAR\b',
        r'\bMOST VALUABLE PLAYER\b',
        r'\b\bMVP\b',
        r'\bCY YOUNG\b',
        r'\bHEISMAN\b',
        r'\bNATIONAL CHAMPIONSHIP\b',
        r'\bWORLD SERIES CHAMPION\b',
        r'\bSTANLEY CUP\b',
        r'\bTO WIN\s+(?:THE\s+)?(?:EAST|WEST|NORTH|SOUTH|AFC|NFC|AL|NL)\b',
    ]
    for pattern in season_keywords:
        if re.search(pattern, txt):
            return True

    # 2. Season-scale statistical prop thresholds (passing yards >= 500, rushing/rec >= 250, TDs >= 5.5, season wins >= 3)
    m_stat = re.search(r'\b(?:OVER|UNDER)\s*\(?(\d+(?:\.\d+)?)\)?\s*(?:\[\s*)?([A-Za-z0-9 +/]+?)(?:\]|\s*\([-+0-9]+\)|$)', txt)
    if m_stat:
        try:
            line_val = float(m_stat.group(1))
            stat_name = m_stat.group(2).strip()

            # Passing yards >= 500.0 (NFL single-game lines are ~200-320, season lines are 3000-4500)
            if re.search(r'\b(?:PASS|PASSING)\s*(?:YARDS?|YDS?)\b', stat_name) and line_val >= 500.0:
                return True

            # Rushing / Receiving yards >= 250.0 (NFL single-game lines are ~30-110, season lines are 600-1500)
            if re.search(r'\b(?:RUSH|RUSHING|REC|RECEIVING)\s*(?:YARDS?|YDS?)\b', stat_name) and line_val >= 250.0:
                return True

            # Any generic yards >= 250.0
            if re.search(r'\b(?:YARDS?|YDS?)\b', stat_name) and line_val >= 250.0:
                return True

            # Passing TDs >= 8.0 (single-game max 4-5, season lines 18-35)
            if re.search(r'\b(?:PASS|PASSING)\s*TDS?\b', stat_name) and line_val >= 8.0:
                return True

            # Rushing / Receiving TDs >= 5.5 (single-game max 2-3, season lines 6-15)
            if re.search(r'\b(?:RUSH|REC|RECEIVING|RUSHING)\s*TDS?\b', stat_name) and line_val >= 5.5:
                return True

            # Season win total like OVER 8.5 [ Wins ] or OVER 9.5 WINS
            if re.search(r'\bWINS?\b', stat_name) and line_val >= 3.0:
                return True
        except (ValueError, TypeError):
            pass

    return False


def shorten_vsin_pick_display_text(text):
    if not text:
        return ""
    txt = text.strip()
    # Strip edge/powered-by suffix if present
    txt = re.sub(r"\s*\|\s*\d+(?:\.\d+)?%\s+Edge.*$", "", txt, flags=re.IGNORECASE).strip()

    # Strip league / tournament prefix before market name if any (e.g. "ATP Cincinnati - Money Line - Pablo Carreno Busta ( +104 ) vs Tomas Machac [ 1.5 units ]")
    txt = re.sub(r"^(?:ATP|WTA|ITF|Challenger)\s+[A-Za-z0-9\s/.]+\s*[-–—:]\s*(?:Money\s*Line|ML|Spread|Sets?|Total|Totals)?\s*[-–—:]\s*", "", txt, flags=re.IGNORECASE).strip()

    # Strip embedded matchup before closing units or odds (e.g. "Pablo Carreno Busta ( +104 ) vs Tomas Machac [ 1.5 units ]" or "USC Team Total OVER 48.5 vs San Jose State (-110)")
    txt = re.sub(r"\s+(?:vs\.?|at|@)\s+[A-Za-z0-9\s/.]+\s*(?=\[\s*\d+(?:\.\d+)?\s+units?\s*\])", " ", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"\s+(?:vs\.?|at|@)\s+[A-Za-z0-9\s/.]+\s*(?=\([+-]?\d+\))", " ", txt, flags=re.IGNORECASE).strip()

    # 1. Total/prop pick with matchup prefix (e.g. "Team A vs Team B - UNDER (47.5) (-125) [ 1.5 units ]")
    m_tot = re.search(r"^(?:.+?\s+(?:vs\.?|at|@)\s+.+?)\s*(?:[-–—:]\s*)(.*(?:OVER|UNDER|TEAM TOTAL|TT).*)", txt, flags=re.IGNORECASE)
    if m_tot:
        return m_tot.group(1).strip()

    # 2. Side pick with spread suffix (e.g. "TCU (-8) (-108) vs North Carolina" or "Cowboys (+1.5) (-118) at Cardinals")
    m_side = re.search(r"^(.*?\([+-]?\d+(?:\.\d+)?\)(?:\s*\([+-]?\d+\))?)\s+(?:vs\.?|at|@)\s+.*$", txt, flags=re.IGNORECASE)
    if m_side:
        return m_side.group(1).strip()

    # 3. Moneyline / Line pick with matchup suffix (e.g. "Dodgers ML (-150) vs Giants" or "Pablo (+1.5 Sets) (-130) vs Tomas")
    m_ml = re.search(r"^(.*?(?:ML|MONEYLINE|RUN LINE|PUCK LINE|SETS?)(?:\s*\([+-]?\d+\))?)\s+(?:vs\.?|at|@)\s+.*$", txt, flags=re.IGNORECASE)
    if m_ml:
        return m_ml.group(1).strip()

    # 4. Matchup prefix before dash for sides (e.g. "Yankees vs Red Sox - Red Sox ML (+120)")
    m_dash = re.search(r"^.+?\s+(?:vs\.?|at|@)\s+.+?\s*[-–—:]\s*(.+)$", txt, flags=re.IGNORECASE)
    if m_dash:
        return m_dash.group(1).strip()

    # 5. General "vs Team" / "at Team" at the end of the text if nothing else matched
    m_end_vs = re.search(r"^(.*?)\s+(?:vs\.?|at|@)\s+[A-Za-z0-9\s/.]+$", txt, flags=re.IGNORECASE)
    if m_end_vs and len(m_end_vs.group(1).strip()) >= 3:
        return m_end_vs.group(1).strip()

    return txt


def group_vsin_picks(picks):
    """
    Groups duplicate VSiN picks with the same selection/text into a single entry.
    If multiple experts made the same pick, displays '<N> Experts:' and provides
    the comma-separated list of expert names in 'experts_csv' for hover expansion.
    """
    if not picks:
        return []

    from collections import OrderedDict
    grouped = OrderedDict()

    for p in picks:
        text = (p.get("text") or "").strip()
        key = text.lower()
        if key not in grouped:
            grouped[key] = {
                "text": text,
                "experts": [p.get("expert") or "Unknown"],
                "scores": [p.get("score")] if p.get("score") is not None else [],
                "is_prop": p.get("is_prop", False),
            }
        else:
            exp = p.get("expert") or "Unknown"
            if exp not in grouped[key]["experts"]:
                grouped[key]["experts"].append(exp)
            if p.get("score") is not None:
                grouped[key]["scores"].append(p.get("score"))

    result = []
    for item in grouped.values():
        experts = item["experts"]
        scores = item["scores"]
        avg_score = round(sum(scores) / len(scores), 1) if scores else None
        experts_count = len(experts)
        experts_csv = ", ".join(experts)

        if experts_count == 1:
            expert_label = f"{experts[0]}:"
        else:
            expert_label = f"{experts_count} Experts:"

        result.append({
            "text": item["text"],
            "expert": experts[0] if experts_count == 1 else f"{experts_count} Experts",
            "expert_label": expert_label,
            "experts_count": experts_count,
            "experts_csv": experts_csv,
            "experts_list": experts,
            "score": avg_score,
            "is_prop": item["is_prop"],
        })
    return result


def attach_vsin_picks(rows, model_type="moe"):
    if not rows:
        return
    game_ids = [r["id"] for r in rows if r.get("id")]
    if not game_ids:
        return

    sql = """
        SELECT d.id AS game_id,
               p.expert_name, p.pick_text, p.average_score, p.prop, p.mid, p.vsingameid,
               p.score_openai, p.score_gemini, p.score_claude, p.score_ai
        FROM temp.picks p
        JOIN sports.data d ON (
            (
                p.sports_data_id = d.id
                OR (
                    (p.sports_data_id IS NULL OR p.sports_data_id = 0)
                    AND p.vsingameid IS NOT NULL AND p.vsingameid != '' AND (p.vsingameid = d.dk_id OR p.vsingameid = d.pk_id)
                )
            )
            AND (
                CASE 
                    WHEN p.vsingameid ~ '^[0-9]{8}' THEN d.date::date = to_date(substring(p.vsingameid from 1 for 8), 'YYYYMMDD')
                    WHEN UPPER(d.sport) SIMILAR TO '%%(UFC|MMA|TEN|TENNIS|GOLF)%%' THEN true
                    WHEN p.created_at IS NOT NULL THEN (
                        CASE 
                            WHEN UPPER(d.sport) IN ('MLB', 'CBASE') THEN d.date::date = p.created_at::date
                            ELSE abs(d.date::date - p.created_at::date) <= 3
                        END
                    )
                    ELSE true
                END
            )
        )
        WHERE d.id IN %s;
    """
    from .vsin import is_prop_pick
    picks_by_game = {}
    prop_picks_by_game = {}
    seen_keys = set()
    with connection.cursor() as cursor:
        try:
            cursor.execute(sql, [tuple(game_ids)])
            for row_tuple in cursor.fetchall():
                if not row_tuple or not row_tuple[0]:
                    continue
                gid = row_tuple[0]
                expert = row_tuple[1]
                pick_text = row_tuple[2]
                avg_score = row_tuple[3]
                is_prop = row_tuple[4]
                mid = row_tuple[5]
                vsingameid = row_tuple[6]
                sc_openai = row_tuple[7] if len(row_tuple) > 7 else None
                sc_gemini = row_tuple[8] if len(row_tuple) > 8 else None
                sc_claude = row_tuple[9] if len(row_tuple) > 9 else None
                sc_ai = row_tuple[10] if len(row_tuple) > 10 else None

                clean_text = clean_vsin_pick_text(pick_text)
                if is_season_future_prop(clean_text) or is_season_future_prop(pick_text):
                    continue

                expert_clean = (expert or "VSiN Expert").strip()
                dedup_key = (gid, expert_clean.lower(), clean_text.lower())
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                resolved_sc = resolve_pick_score(avg_score, sc_openai, sc_gemini, sc_claude, sc_ai, model_type=model_type)
                shortened_text = shorten_vsin_pick_display_text(clean_text)

                # Store player props in prop_picks_by_game so we can preview up to 3 inline on the main board
                # and link any overflow to the dedicated P & A (Props & Alts) page
                if is_prop_pick(clean_text, bool(is_prop)):
                    prop_picks_by_game.setdefault(gid, []).append({
                        "mid": mid,
                        "expert": expert_clean,
                        "text": shortened_text or clean_text or "",
                        "raw_text": pick_text or "",
                        "full_text": clean_text or "",
                        "score": resolved_sc,
                        "is_prop": True,
                        "vsingameid": vsingameid or "",
                    })
                    continue

                if gid not in picks_by_game:
                    picks_by_game[gid] = []

                is_prop_flag = is_derivative_or_prop(clean_text, is_prop)
                picks_by_game[gid].append({
                    "mid": mid,
                    "expert": expert_clean,
                    "text": shortened_text or "",
                    "raw_text": pick_text or "",
                    "full_text": clean_text or "",
                    "score": resolved_sc,
                    "is_prop": is_prop_flag,
                    "vsingameid": vsingameid or "",
                })
        except Exception:
            pass

        # Fallback in-memory matching for recent unlinked / orphaned picks (e.g. moved tennis matches)
        try:
            cursor.execute("""
                SELECT p.mid, p.vsingameid, p.sport, p.expert_name, p.pick_text, p.created_at, p.average_score, p.prop,
                       p.score_openai, p.score_gemini, p.score_claude, p.score_ai
                FROM temp.picks p
                WHERE (p.sports_data_id IS NULL OR p.sports_data_id = 0)
                  AND p.created_at >= CURRENT_DATE - INTERVAL '4 days'
                  AND p.pick_text IS NOT NULL AND p.pick_text != ''
                ORDER BY p.created_at DESC;
            """)
            unmatched_picks = cursor.fetchall()
            for pick in unmatched_picks:
                p_mid = pick[0]
                p_vsid = pick[1]
                p_sport = pick[2]
                p_expert = pick[3]
                p_text = pick[4]
                p_created = pick[5]
                p_avg = pick[6]
                p_prop = pick[7]
                sc_openai = pick[8] if len(pick) > 8 else None
                sc_gemini = pick[9] if len(pick) > 9 else None
                sc_claude = pick[10] if len(pick) > 10 else None
                sc_ai = pick[11] if len(pick) > 11 else None

                clean_ptext = clean_vsin_pick_text(p_text)
                if is_season_future_prop(clean_ptext) or is_season_future_prop(p_text):
                    continue
                clean_for_match = re.sub(r'\([^)]*\)', '', clean_ptext)
                clean_for_match = re.sub(r'\[\s*\d+(?:\.\d+)?\s+units?\s*\]', '', clean_for_match, flags=re.IGNORECASE)
                p_sport_up = (p_sport or "").upper()
                is_tennis = any(s in p_sport_up for s in ["TEN", "TENNIS"])
                is_baseball = any(s in p_sport_up for s in ["MLB", "CBASE", "BASEBALL"])

                for r in rows:
                    gid = r.get("id")
                    if not gid:
                        continue
                    g_sport_up = (r.get("sport") or "").upper()
                    away_name = r.get("away_team") or ""
                    home_name = r.get("home_team") or ""
                    raw_dt = r.get("raw_date")
                    gdate_str = str(r.get("date") or "")

                    # In Baseball: require exact match date from vsingameid YYYYMMDD or created_at
                    if is_baseball or g_sport_up in ("MLB", "CBASE"):
                        m_vdt = re.search(r'^(\d{4})(\d{2})(\d{2})', p_vsid or "")
                        if m_vdt:
                            p_vdt_str = f"{m_vdt.group(1)}-{m_vdt.group(2)}-{m_vdt.group(3)}"
                            if p_vdt_str != gdate_str:
                                continue
                        elif p_created and str(p_created.date()) != gdate_str:
                            continue

                    # Check if pick matches both teams/players in the game
                    m_vs = re.search(r'([A-Za-z0-9\s/.]+?)\s+(?:vs\.?|at)\s+([A-Za-z0-9\s/.]+)', clean_for_match, re.IGNORECASE)
                    matched_this_game = False
                    if m_vs:
                        p1_raw = m_vs.group(1).split(" - ")[-1].strip()
                        p2_raw = m_vs.group(2).split(" - ")[0].split(" [")[0].strip()
                        if (match_person_names(p1_raw, away_name) and match_person_names(p2_raw, home_name)) or \
                           (match_person_names(p1_raw, home_name) and match_person_names(p2_raw, away_name)):
                            matched_this_game = True

                    if matched_this_game:
                        expert_clean = (p_expert or "VSiN Expert").strip()
                        dedup_key = (gid, expert_clean.lower(), clean_ptext.lower())
                        if dedup_key not in seen_keys:
                            seen_keys.add(dedup_key)
                            # Persist sports_data_id so future SQL joins find it immediately
                            try:
                                cursor.execute("UPDATE temp.picks SET sports_data_id = %s WHERE mid = %s;", (gid, p_mid))
                            except Exception:
                                pass
                            resolved_sc = resolve_pick_score(p_avg, sc_openai, sc_gemini, sc_claude, sc_ai, model_type=model_type)
                            shortened_ptext = shorten_vsin_pick_display_text(clean_ptext)
                            if is_prop_pick(clean_ptext, bool(p_prop)):
                                prop_picks_by_game.setdefault(gid, []).append({
                                    "mid": p_mid,
                                    "expert": expert_clean,
                                    "text": shortened_ptext or clean_ptext or "",
                                    "raw_text": p_text or "",
                                    "full_text": clean_ptext or "",
                                    "score": resolved_sc,
                                    "is_prop": True,
                                    "vsingameid": p_vsid or "",
                                })
                                break
                            if gid not in picks_by_game:
                                picks_by_game[gid] = []
                            is_prop_flag = is_derivative_or_prop(clean_ptext, p_prop)
                            picks_by_game[gid].append({
                                "mid": p_mid,
                                "expert": expert_clean,
                                "text": shortened_ptext or "",
                                "raw_text": p_text or "",
                                "full_text": clean_ptext or "",
                                "score": resolved_sc,
                                "is_prop": is_prop_flag,
                                "vsingameid": p_vsid or "",
                            })
                        break
        except Exception:
            pass

        # Also attach any Golden Props (from sports.goldmine_props_alerts) for these games
        try:
            cursor.execute("""
                SELECT sports_data_id, signal_type, pick_text, ai_50_50_score
                FROM sports.goldmine_props_alerts
                WHERE sports_data_id IN %s;
            """, [tuple(game_ids)])
            for gm_row in cursor.fetchall():
                gm_gid = gm_row[0]
                gm_sig = gm_row[1] or "GOLDMINE"
                gm_txt = (gm_row[2] or "").strip()
                gm_sc = float(gm_row[3]) if gm_row[3] is not None else None
                if gm_txt:
                    prop_picks_by_game.setdefault(gm_gid, []).append({
                        "mid": f"gm_{gm_gid}_{gm_txt[:20]}",
                        "expert": "🪙 Goldmine",
                        "text": gm_txt,
                        "raw_text": gm_txt,
                        "full_text": gm_txt,
                        "score": gm_sc,
                        "is_prop": True,
                        "vsingameid": "",
                    })
        except Exception:
            pass

    for r in rows:
        gid = r.get("id")
        picks = picks_by_game.get(gid, [])
        raw_game_props = prop_picks_by_game.get(gid, [])
        grouped_props = group_vsin_picks(raw_game_props)
        grouped_props.sort(
            key=lambda p: (
                0 if "chao" in (p.get("experts_csv") or "").lower() or "goldmine" in (p.get("experts_csv") or "").lower() else 1,
                -(float(p.get("score") or 0.0)),
            )
        )
        r["prop_picks_count"] = len(raw_game_props)
        r["board_props_preview"] = grouped_props[:3]
        r["board_props_overflow_count"] = max(0, len(grouped_props) - 3)
        r["vsin_count"] = len(picks)
        r["vsin_picks"] = picks
        r["vsin_has_overlap"] = bool(picks)

        side_picks = []
        total_picks = []
        for p in picks:
            if is_total_or_prop_vsin_pick(p.get("text"), p.get("is_prop")):
                total_picks.append(p)
            else:
                side_picks.append(p)
        r["vsin_side_picks"] = side_picks
        r["vsin_total_picks"] = total_picks
        r["vsin_side_picks_grouped"] = group_vsin_picks(side_picks)
        r["vsin_total_picks_grouped"] = group_vsin_picks(total_picks)
        r["vsin_picks_grouped"] = group_vsin_picks(picks)

        if picks:
            tooltip_lines = [f"{len(picks)} VSiN Expert Pick{'s' if len(picks) > 1 else ''}:"]
            for p in picks:
                score_str = f" [AI: {int(round(p['score']))}]" if p.get("score") is not None else ""
                prop_tag = " (Prop/1H)" if p.get("is_prop") else ""
                tooltip_lines.append(f"• {p['expert']}: {p['text']}{score_str}{prop_tag}")
            r["vsin_tooltip"] = "\n".join(tooltip_lines)
        else:
            r["vsin_tooltip"] = ""


NFL_HEALTH_TEAMS = {
    "ARI": "Cardinals", "ATL": "Falcons", "BAL": "Ravens", "BUF": "Bills",
    "CAR": "Panthers", "CHI": "Bears", "CIN": "Bengals", "CLE": "Browns",
    "DAL": "Cowboys", "DEN": "Broncos", "DET": "Lions", "GB": "Packers",
    "HOU": "Texans", "IND": "Colts", "JAX": "Jaguars", "KC": "Chiefs",
    "LAC": "Chargers", "LAR": "Rams", "LV": "Raiders", "MIA": "Dolphins",
    "MIN": "Vikings", "NE": "Patriots", "NO": "Saints", "NYG": "Giants",
    "NYJ": "Jets", "PHI": "Eagles", "PIT": "Steelers", "SEA": "Seahawks",
    "SF": "49ers", "TB": "Buccaneers", "TEN": "Titans", "WAS": "Commanders"
}

NBA_HEALTH_TEAMS = {
    "ATL": "Hawks", "BOS": "Celtics", "BKN": "Nets", "CHA": "Hornets",
    "CHI": "Bulls", "CLE": "Cavaliers", "DAL": "Mavericks", "DEN": "Nuggets",
    "DET": "Pistons", "GSW": "Warriors", "HOU": "Rockets", "IND": "Pacers",
    "LAC": "Clippers", "LAL": "Lakers", "MEM": "Grizzlies", "MIA": "Heat",
    "MIL": "Bucks", "MIN": "Timberwolves", "NOP": "Pelicans", "NYK": "Knicks",
    "OKC": "Thunder", "ORL": "Magic", "PHI": "76ers", "PHX": "Suns",
    "POR": "Trailblazers", "SAC": "Kings", "SAS": "Spurs", "TOR": "Raptors",
    "UTA": "Jazz", "WAS": "Wizards"
}


def team_matches_health(data_team_str, team_abbr, sport):
    if not data_team_str or not team_abbr:
        return False
    s = str(data_team_str).lower()
    abbr = team_abbr.lower()
    if abbr in s.split():
        return True
    if abbr == "was" and ("commander" in s or "washington" in s or "wizards" in s):
        return True
    if abbr == "ne" and ("patriot" in s or "england" in s):
        return True
    if abbr == "no" and ("saint" in s or "orleans" in s or "pelican" in s):
        return True
    if abbr == "gb" and ("packer" in s or "green bay" in s):
        return True
    if abbr == "kc" and ("chief" in s or "kansas" in s):
        return True
    if abbr == "lv" and ("raider" in s or "vegas" in s):
        return True
    if abbr == "tb" and ("buccaneer" in s or "tampa" in s):
        return True
    if abbr == "sf" and ("49er" in s or "francisco" in s):
        return True
    if abbr in ("lac", "lar") and "los angeles" in s:
        if abbr == "lac" and ("charger" in s or "clipper" in s):
            return True
        if abbr == "lar" and "ram" in s:
            return True
    if abbr in ("nyg", "nyj", "nyk") and "new york" in s:
        if abbr == "nyg" and "giant" in s:
            return True
        if abbr == "nyj" and "jet" in s:
            return True
        if abbr == "nyk" and "knick" in s:
            return True
    mapping = NFL_HEALTH_TEAMS if "nfl" in str(sport).lower() else NBA_HEALTH_TEAMS
    mascot = mapping.get(team_abbr.upper(), "").lower()
    if mascot and mascot in s:
        return True
    return False


def get_health_badge_meta(score, offense=None, defense=None):
    if score is None:
        return None, "", "", ""
    try:
        f_score = round(float(score), 1)
    except (ValueError, TypeError):
        return None, "", "", ""

    score_str = f"{f_score:.1f}" if f_score < 100 else f"{int(f_score)}"
    if f_score >= 90.0:
        h_class = "health-green"
        h_style = "background: rgba(34, 197, 94, 0.22); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.5); font-weight: 800; font-size: 11px; padding: 1px 5px; margin-right: 6px; border-radius: 4px; display: inline-block; vertical-align: middle;"
    elif f_score >= 80.0:
        h_class = "health-yellow"
        h_style = "background: rgba(234, 179, 8, 0.22); color: #facc15; border: 1px solid rgba(234, 179, 8, 0.5); font-weight: 800; font-size: 11px; padding: 1px 5px; margin-right: 6px; border-radius: 4px; display: inline-block; vertical-align: middle;"
    else:
        h_class = "health-red"
        h_style = "background: rgba(239, 68, 68, 0.22); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.5); font-weight: 800; font-size: 11px; padding: 1px 5px; margin-right: 6px; border-radius: 4px; display: inline-block; vertical-align: middle;"

    off_str = f"{float(offense):.1f}" if offense is not None else "-"
    def_str = f"{float(defense):.1f}" if defense is not None else "-"
    h_title = f"SIC Health Score: {score_str} (Offense: {off_str}, Defense: {def_str})"
    return score_str, h_class, h_style, h_title


def attach_health_grades(rows):
    if not rows:
        return
    game_ids = [r["id"] for r in rows if r.get("id")]
    if not game_ids:
        return

    # Query both gametime health grades and weekly health grades with gametime prioritized
    health_by_game = {}
    try:
        placeholders = ", ".join(["%s"] * len(game_ids))
        sql = f"""
            SELECT 
                sports_data_id, team, team_overall, offense, defense, 1 as priority
            FROM sports.health_grades_gametime
            WHERE sports_data_id IN ({placeholders}) AND team_overall IS NOT NULL
            UNION ALL
            SELECT 
                sports_data_id, team, team_overall, offense, defense, 2 as priority
            FROM sports.health_grades
            WHERE sports_data_id IN ({placeholders}) AND team_overall IS NOT NULL
            ORDER BY priority ASC;
        """
        with connection.cursor() as cursor:
            cursor.execute(sql, game_ids + game_ids)
            for row_data in cursor.fetchall():
                if len(row_data) >= 5:
                    gid = row_data[0]
                    team_abbr = row_data[1]
                    overall = row_data[2]
                    off = row_data[3]
                    def_score = row_data[4]
                    if gid not in health_by_game:
                        health_by_game[gid] = {}
                    if team_abbr not in health_by_game[gid]:
                        health_by_game[gid][team_abbr] = {
                            "overall": overall,
                            "offense": off,
                            "defense": def_score,
                        }
    except Exception:
        pass

    for r in rows:
        gid = r.get("id")
        sport = (r.get("sport") or r.get("sport_prefix") or "").upper()
        h_dict = health_by_game.get(gid, {})
        away_name = r.get("away_team") or ""
        home_name = r.get("home_team") or ""

        away_h = None
        home_h = None
        for abbr, h_info in h_dict.items():
            if team_matches_health(away_name, abbr, sport):
                away_h = h_info
            elif team_matches_health(home_name, abbr, sport):
                home_h = h_info

        if away_h:
            sc_str, h_cls, h_sty, h_ttl = get_health_badge_meta(away_h["overall"], away_h.get("offense"), away_h.get("defense"))
            r["away_health_score"] = sc_str
            r["away_health_class"] = h_cls
            r["away_health_style"] = h_sty
            r["away_health_title"] = h_ttl
            r["raw_away_health_score"] = float(away_h["overall"])
        else:
            r["away_health_score"] = None
            r["away_health_class"] = ""
            r["away_health_style"] = ""
            r["away_health_title"] = ""
            r["raw_away_health_score"] = None

        if home_h:
            sc_str, h_cls, h_sty, h_ttl = get_health_badge_meta(home_h["overall"], home_h.get("offense"), home_h.get("defense"))
            r["home_health_score"] = sc_str
            r["home_health_class"] = h_cls
            r["home_health_style"] = h_sty
            r["home_health_title"] = h_ttl
            r["raw_home_health_score"] = float(home_h["overall"])
        else:
            r["home_health_score"] = None
            r["home_health_class"] = ""
            r["home_health_style"] = ""
            r["home_health_title"] = ""
            r["raw_home_health_score"] = None

        if r.get("raw_away_health_score") is not None and r.get("raw_home_health_score") is not None:
            raw_diff = round(r["raw_away_health_score"] - r["raw_home_health_score"], 1)
            abs_diff = round(abs(raw_diff), 1)
            r["health_diff"] = raw_diff
            r["abs_health_diff"] = abs_diff
            r["health_gap_delta"] = f"Δ {abs_diff:.1f}"

            lead_name = away_name if raw_diff > 0 else (home_name if raw_diff < 0 else "")
            lead_short = (lead_name.split()[0] if lead_name else "").strip()
            r["health_lead_team"] = lead_short

            # Color blended scale based on abs(health grade difference)
            if abs_diff >= 10.0:
                # 10+ High Edge (Emerald / Green)
                r["health_gap_class"] = "health-gap-high"
                r["health_gap_style"] = "background: rgba(34, 197, 94, 0.22); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.5); font-weight: 800; font-size: 11px; padding: 1px 6px; border-radius: 4px; display: inline-block;"
                r["health_gap_label_color"] = "#4ade80"
                r["health_gap_label"] = f"Health Grade Gap ({lead_short} +{abs_diff:.1f})" if lead_short else "Health Grade Gap"
                r["health_gap_tooltip"] = f"High Health Edge: {lead_name} +{abs_diff:.1f} advantage (78.6% Historical ATS Win Rate)"
            elif abs_diff >= 3.0:
                # 3-10 Moderate / Solid Edge (Color blended Amber / Yellow)
                if abs_diff >= 7.0:
                    r["health_gap_class"] = "health-gap-solid"
                    r["health_gap_style"] = "background: rgba(234, 179, 8, 0.22); color: #facc15; border: 1px solid rgba(234, 179, 8, 0.5); font-weight: 800; font-size: 11px; padding: 1px 6px; border-radius: 4px; display: inline-block;"
                    r["health_gap_label_color"] = "#facc15"
                else:
                    r["health_gap_class"] = "health-gap-med"
                    r["health_gap_style"] = "background: rgba(56, 189, 248, 0.2); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.45); font-weight: 800; font-size: 11px; padding: 1px 6px; border-radius: 4px; display: inline-block;"
                    r["health_gap_label_color"] = "#38bdf8"
                r["health_gap_label"] = f"Health Grade Gap ({lead_short} +{abs_diff:.1f})" if lead_short else "Health Grade Gap"
                r["health_gap_tooltip"] = f"Moderate Health Edge: {lead_name} +{abs_diff:.1f} advantage (65.6% Historical ATS Win Rate)"
            else:
                # Between -3 and 3: Gray
                r["health_gap_class"] = "health-gap-gray"
                r["health_gap_style"] = "background: rgba(148, 163, 184, 0.15); color: #94a3b8; border: 1px solid rgba(148, 163, 184, 0.3); font-weight: 700; font-size: 11px; padding: 1px 6px; border-radius: 4px; display: inline-block;"
                r["health_gap_label_color"] = "#94a3b8"
                r["health_gap_label"] = "Health Grade Gap"
                r["health_gap_tooltip"] = "Even Health: <3.0 point difference (Coin Flip / Noise)"
        else:
            r["health_diff"] = None
            r["abs_health_diff"] = None
            r["health_gap_delta"] = ""
            r["health_lead_team"] = ""
            r["health_gap_class"] = ""
            r["health_gap_style"] = ""
            r["health_gap_label_color"] = ""
            r["health_gap_label"] = ""
            r["health_gap_tooltip"] = ""


def attach_covers_telemetry(rows):
    """
    Attaches Covers.com live game clock/period (`live_clock`), live total pace projection
    (`trending_to` / `trending_total`), live spread margin (`covers_cover_by`), and
    `covers_matchup_url` onto board rows.
    """
    if not rows:
        return
    game_ids = [r["id"] for r in rows if r.get("id")]
    if not game_ids:
        return

    covers_by_id = {}
    team_logos_map = {}
    try:
        placeholders = ", ".join(["%s"] * len(game_ids))
        sql = f"""
            SELECT id, live_clock, trending_total, trending_to, covers_cover_by,
                   covers_matchup_url, covers_id, away_logo_url, home_logo_url,
                   tickets_covers, tickets_covers_t, tickets_covers_ml,
                   top10_covers, top10_covers_t, top10_covers_ml,
                   picks_covers, picks_covers_t, picks_covers_ml,
                   top10_picks_covers, top10_picks_covers_t, top10_picks_covers_ml
            FROM sports.data
            WHERE id IN ({placeholders})
        """
        with connection.cursor() as cursor:
            cursor.execute(sql, game_ids)
            for row_data in cursor.fetchall():
                if row_data and row_data[0] is not None:
                    covers_by_id[row_data[0]] = {
                        "live_clock": row_data[1],
                        "trending_total": row_data[2],
                        "trending_to": row_data[3],
                        "covers_cover_by": row_data[4],
                        "covers_matchup_url": row_data[5],
                        "covers_id": row_data[6],
                        "away_logo_url": row_data[7] if len(row_data) > 7 else None,
                        "home_logo_url": row_data[8] if len(row_data) > 8 else None,
                        "tickets_covers": row_data[9] if len(row_data) > 9 else None,
                        "tickets_covers_t": row_data[10] if len(row_data) > 10 else None,
                        "tickets_covers_ml": row_data[11] if len(row_data) > 11 else None,
                        "top10_covers": row_data[12] if len(row_data) > 12 else None,
                        "top10_covers_t": row_data[13] if len(row_data) > 13 else None,
                        "top10_covers_ml": row_data[14] if len(row_data) > 14 else None,
                        "picks_covers": row_data[15] if len(row_data) > 15 else None,
                        "picks_covers_t": row_data[16] if len(row_data) > 16 else None,
                        "picks_covers_ml": row_data[17] if len(row_data) > 17 else None,
                        "top10_picks_covers": row_data[18] if len(row_data) > 18 else None,
                        "top10_picks_covers_t": row_data[19] if len(row_data) > 19 else None,
                        "top10_picks_covers_ml": row_data[20] if len(row_data) > 20 else None,
                    }
            cursor.execute("SELECT UPPER(sport), UPPER(team_name), static_url FROM sports.team_logos")
            for sp_u, tm_u, st_u in cursor.fetchall():
                if sp_u and tm_u and st_u:
                    team_logos_map[(sp_u, tm_u)] = st_u
    except Exception:
        pass

    for r in rows:
        gid = r.get("id")
        info = covers_by_id.get(gid) or {}
        raw = r.get("raw") or {}
        sp_up = (r.get("sport") or r.get("sport_prefix") or "").upper()
        live_clock = info.get("live_clock") or raw.get("live_clock") or r.get("live_clock")
        trending_total = info.get("trending_total") if info.get("trending_total") is not None else raw.get("trending_total")
        trending_to = info.get("trending_to") or raw.get("trending_to") or r.get("trending_to")
        if not trending_to and trending_total is not None:
            try:
                t_val = float(trending_total)
                t_str = f"{int(t_val)}" if t_val % 1 == 0 else f"{t_val:g}"
                trending_to = f"Trending to {t_str}"
            except (ValueError, TypeError):
                pass
        covers_cover_by = info.get("covers_cover_by") or raw.get("covers_cover_by") or r.get("covers_cover_by")
        covers_matchup_url = info.get("covers_matchup_url") or raw.get("covers_matchup_url") or r.get("covers_matchup_url")
        away_logo_url = (
            info.get("away_logo_url")
            or raw.get("away_logo_url")
            or team_logos_map.get((sp_up, (r.get("away_team") or "").upper()))
        )
        home_logo_url = (
            info.get("home_logo_url")
            or raw.get("home_logo_url")
            or team_logos_map.get((sp_up, (r.get("home_team") or "").upper()))
        )

        r["live_clock"] = live_clock if not r.get("is_final") else None
        r["trending_total"] = trending_total
        r["trending_to"] = trending_to
        r["covers_cover_by"] = covers_cover_by
        r["covers_matchup_url"] = covers_matchup_url
        r["away_logo_url"] = away_logo_url
        r["home_logo_url"] = home_logo_url

        if not r.get("is_final") and (r["live_clock"] or str(r.get("status") or "").lower() in ("inprogress", "halftime", "live")):
            r["is_live"] = True

        for k_cov in (
            "tickets_covers", "tickets_covers_t", "tickets_covers_ml",
            "top10_covers", "top10_covers_t", "top10_covers_ml",
            "picks_covers", "picks_covers_t", "picks_covers_ml",
            "top10_picks_covers", "top10_picks_covers_t", "top10_picks_covers_ml",
        ):
            r[k_cov] = info.get(k_cov) if info.get(k_cov) is not None else raw.get(k_cov)

        sp_mkt = next((m for m in (r.get("markets") or []) if m.get("key") == "spread"), None)
        ml_mkt = next((m for m in (r.get("markets") or []) if m.get("key") == "moneyline"), None)
        has_spread_line = bool(sp_mkt and sp_mkt.get("line") is not None)
        if sp_up in ("NHL", "MLB", "TEN", "UFC") and not has_spread_line:
            click_mkt = "moneyline"
        else:
            click_mkt = "spread" if has_spread_line or not (ml_mkt and ml_mkt.get("line") is not None) else "moneyline"
        r["live_click_market"] = click_mkt
        r["away_live_analysis_url"] = f"/betsy/games/{gid}/{click_mkt}/away/?live=1#live-in-play-section" if gid else ""
        r["home_live_analysis_url"] = f"/betsy/games/{gid}/{click_mkt}/home/?live=1#live-in-play-section" if gid else ""

        r["away_is_covering"] = False
        r["home_is_covering"] = False
        r["away_cover_badge"] = ""
        r["home_cover_badge"] = ""
        r["total_pace_badge"] = ""
        r["total_pace_class"] = ""

        a_sc_raw = r.get("raw_away_score")
        h_sc_raw = r.get("raw_home_score")
        has_num_scores = (a_sc_raw is not None and h_sc_raw is not None)
        try:
            f_away = float(a_sc_raw) if has_num_scores else None
            f_home = float(h_sc_raw) if has_num_scores else None
        except (ValueError, TypeError):
            f_away, f_home = None, None
            has_num_scores = False

        away_name = r.get("away_team") or "Away"
        home_name = r.get("home_team") or "Home"

        for m in r.get("markets") or []:
            m_key = m.get("key")
            m["live_cover_side"] = None
            m["live_cover_label"] = ""
            m["live_cover_class"] = ""
            m["pace_status_label"] = ""
            m["pace_status_class"] = ""
            m["current_points_label"] = ""

            if m_key == "spread":
                m["covers_cover_by"] = covers_cover_by
                m["live_clock"] = r["live_clock"]
                if r.get("is_live") and has_num_scores and m.get("line") is not None:
                    try:
                        sp_val = float(m["line"])
                        diff = round((f_home + sp_val) - f_away, 2)
                        if diff > 0.001:
                            m["live_cover_side"] = "home"
                            m["live_cover_label"] = f"✅ {home_name} Covering (+{diff:g})"
                            m["live_cover_class"] = "live-cov-green"
                            r["home_is_covering"] = True
                            r["home_cover_badge"] = f"COVERING (+{diff:g})"
                        elif diff < -0.001:
                            m["live_cover_side"] = "away"
                            m["live_cover_label"] = f"✅ {away_name} Covering (+{abs(diff):g})"
                            m["live_cover_class"] = "live-cov-green"
                            r["away_is_covering"] = True
                            r["away_cover_badge"] = f"COVERING (+{abs(diff):g})"
                        else:
                            m["live_cover_side"] = "push"
                            m["live_cover_label"] = "⚖️ On the Number (Push)"
                            m["live_cover_class"] = "live-cov-amber"
                    except (ValueError, TypeError):
                        pass

            elif m_key == "moneyline":
                m["live_clock"] = r["live_clock"]
                if r.get("is_live") and has_num_scores:
                    if r.get("is_tennis") and r.get("away_reg_score") is not None and r.get("home_reg_score") is not None:
                        a_s, h_s = int(r["away_reg_score"]), int(r["home_reg_score"])
                        lead_diff = h_s - a_s
                    else:
                        lead_diff = round(f_home - f_away, 2)
                    if lead_diff > 0:
                        m["live_cover_side"] = "home"
                        m["live_cover_label"] = f"✅ {home_name} Leading ({r.get('home_score')}-{r.get('away_score')})"
                        m["live_cover_class"] = "live-cov-green"
                        if not has_spread_line:
                            r["home_is_covering"] = True
                            r["home_cover_badge"] = "LEADING"
                    elif lead_diff < 0:
                        m["live_cover_side"] = "away"
                        m["live_cover_label"] = f"✅ {away_name} Leading ({r.get('away_score')}-{r.get('home_score')})"
                        m["live_cover_class"] = "live-cov-green"
                        if not has_spread_line:
                            r["away_is_covering"] = True
                            r["away_cover_badge"] = "LEADING"
                    else:
                        m["live_cover_side"] = "push"
                        m["live_cover_label"] = f"⚖️ Tied ({r.get('away_score')}-{r.get('home_score')})"
                        m["live_cover_class"] = "live-cov-amber"

            elif m_key == "total":
                m["trending_to"] = trending_to
                m["trending_total"] = trending_total
                m["live_clock"] = r["live_clock"]
                if r.get("is_live"):
                    cur_tot = round(f_away + f_home, 2) if has_num_scores else None
                    if cur_tot is not None and not r.get("is_tennis"):
                        m["current_points_label"] = f"Current Total: {cur_tot:g}"
                    tot_line = m.get("line")
                    if trending_total is not None and tot_line is not None:
                        try:
                            f_proj = float(trending_total)
                            f_tline = float(tot_line)
                            p_diff = round(f_proj - f_tline, 1)
                            if p_diff >= 1.5:
                                m["live_cover_side"] = "over"
                                m["pace_status_label"] = f"🔥 ON PACE OVER · Proj {f_proj:g} vs {f_tline:g} ({p_diff:+.1f})"
                                m["pace_status_class"] = "pace-over"
                                r["total_pace_badge"] = f"🔥 Pace {f_proj:g} (OVER {p_diff:+.1f})"
                                r["total_pace_class"] = "pace-over"
                            elif p_diff <= -1.5:
                                m["live_cover_side"] = "under"
                                m["pace_status_label"] = f"❄️ ON PACE UNDER · Proj {f_proj:g} vs {f_tline:g} ({p_diff:+.1f})"
                                m["pace_status_class"] = "pace-under"
                                r["total_pace_badge"] = f"❄️ Pace {f_proj:g} (UNDER {p_diff:+.1f})"
                                r["total_pace_class"] = "pace-under"
                            else:
                                m["live_cover_side"] = "neutral"
                                m["pace_status_label"] = f"⚖️ ON PACE AT LINE · Proj {f_proj:g} vs {f_tline:g} ({p_diff:+.1f})"
                                m["pace_status_class"] = "pace-even"
                                r["total_pace_badge"] = f"⚖️ Pace {f_proj:g} (On Line)"
                                r["total_pace_class"] = "pace-even"
                        except (ValueError, TypeError):
                            pass
                    elif trending_to:
                        m["pace_status_label"] = f"📈 {trending_to}"
                        m["pace_status_class"] = "pace-even"
                        r["total_pace_badge"] = f"📈 {trending_to}"
                        r["total_pace_class"] = "pace-even"
                    elif cur_tot is not None and tot_line is not None and not r.get("is_tennis"):
                        try:
                            f_tline = float(tot_line)
                            if cur_tot > f_tline:
                                m["live_cover_side"] = "over"
                                m["pace_status_label"] = f"🔥 OVER CASHED · {cur_tot:g} pts (Line {f_tline:g})"
                                m["pace_status_class"] = "pace-over"
                                r["total_pace_badge"] = f"🔥 OVER ({cur_tot:g} > {f_tline:g})"
                                r["total_pace_class"] = "pace-over"
                            else:
                                rem = round(f_tline - cur_tot, 1)
                                m["pace_status_label"] = f"⏱️ {cur_tot:g} / {f_tline:g} ({rem:g} pts needed for Over)"
                                m["pace_status_class"] = "pace-even"
                        except (ValueError, TypeError):
                            pass

    attach_composite_scores(rows)


_WATCHDOG_SUMMARY_CACHE = {"ts": 0.0, "data": {}}
_SWAC_MEAC_KEYWORDS = (
    "alabama a&m", "alabama st", "alcorn", "arkansas-pine bluff", "pine bluff",
    "bethune-cookman", "bethune cookman", "florida a&m", "grambling", "jackson st",
    "mississippi valley", "mvsu", "prairie view", "texas southern", "southern u",
    "howard", "morgan st", "norfolk st", "delaware st", "coppin st",
    "md-eastern shore", "maryland-eastern shore", "umes", "nc central", "n.c. central",
    "south carolina st", "sc state", "stonehill", "le moyne", "mercyhurst", "west georgia",
)


def _get_cached_watchdog_context() -> dict:
    import json
    import time
    from pathlib import Path

    now_ts = time.time()
    if (now_ts - _WATCHDOG_SUMMARY_CACHE["ts"]) < 60.0:
        return _WATCHDOG_SUMMARY_CACHE["data"]
    summary = {}
    try:
        repo_root = Path(__file__).resolve().parent.parent.parent
        hs_path = repo_root / "health_summary.json"
        if hs_path.is_file():
            summary = json.loads(hs_path.read_text(encoding="utf-8"))
    except Exception:
        summary = {}
    _WATCHDOG_SUMMARY_CACHE["ts"] = now_ts
    _WATCHDOG_SUMMARY_CACHE["data"] = summary if isinstance(summary, dict) else {}
    return _WATCHDOG_SUMMARY_CACHE["data"]


def diagnose_missing_book_feeds(raw: dict, source_badges: list) -> tuple:
    """
    Consults Watchdog telemetry + league coverage rules to explain why specific
    bookmaker feeds are absent on this game (replacing redundant present-book pills),
    and returns `(reasons_list, show_search_button_bool)`.
    """
    present = {str(b or "").strip().lower() for b in (source_badges or [])}
    sport_raw = str(raw.get("sport") or "").strip().upper()
    sp3 = sport_raw[:3]
    is_tennis = sp3 == "TEN" or sport_raw in ("TEN", "TENNIS")
    is_soccer = sp3 == "SOC" or sport_raw in ("SOC", "SOCCER", "MLS", "WSOC", "WORLD-CUP", "WORLDCUP")
    is_ufc = sp3 == "UFC" or "MMA" in sport_raw
    is_final = bool(raw.get("is_final")) or str(raw.get("status") or "").lower() in ("final", "finished", "closed")

    has_dk = ("dk" in present) or any(raw.get(k) is not None for k in ("tickets_dk", "tickets_dk_ml", "tickets_dk_t"))
    has_circa = ("circa" in present) or any(raw.get(k) is not None for k in ("tickets_circa", "tickets_circa_ml", "tickets_circa_t"))
    has_pk = ("pikkit" in present) or bool(raw.get("pk_id")) or any(raw.get(k) is not None for k in ("tickets_pk", "tickets_pk_ml", "tickets_pk_t"))
    has_covers = ("covers" in present) or any(raw.get(k) is not None for k in ("tickets_covers", "tickets_covers_ml", "tickets_covers_t"))
    has_sbd = ("sbd" in present) or any(raw.get(k) is not None for k in ("tickets_sbd", "tickets_sbd_ml", "tickets_sbd_t"))
    has_pp = ("playerprops" in present) or ("pp" in present) or any(raw.get(k) is not None for k in ("tickets_pp", "tickets_pp_ml", "tickets_pp_t"))

    watchdog = _get_cached_watchdog_context()
    logs_meta = (watchdog.get("cron_and_logs") or {}).get("logs") or {}

    def _log_has_error(log_name: str) -> bool:
        entry = logs_meta.get(log_name) or {}
        return bool(entry.get("errors_found") or entry.get("last_error"))

    match_blob = f"{raw.get('away_team') or ''} {raw.get('home_team') or ''}".lower()
    is_swac_or_low_major = sp3 in ("CBB", "CFB") and any(kw in match_blob for kw in _SWAC_MEAC_KEYWORDS)

    reasons = []
    missing_searchable = False

    if is_tennis or is_soccer:
        sport_word = "Tennis" if is_tennis else "Soccer"
        if not has_covers or not has_pp:
            reasons.append(f"Covers & PlayerProps don't cover {sport_word}.")
        if not has_dk:
            if is_tennis:
                reasons.append("DK doesn't post public splits on ATP Challenger / ITF tennis tournaments.")
            else:
                reasons.append("DK doesn't post splits on secondary soccer competitions (or not listed yet).")
            missing_searchable = True
        if not has_pk:
            if _log_has_error("pikkit_refresh_event.log"):
                reasons.append("Watchdog: Pikkit feed reported a sync error — auto-retrying soon.")
            else:
                reasons.append(f"Pikkit match splits not available yet — will try to fix soon.")
            missing_searchable = True
        return reasons[:3], bool(missing_searchable and not is_final)

    if is_ufc:
        if not has_covers:
            reasons.append("Covers doesn't track UFC fight consensus splits.")
        if not has_dk or not has_pk:
            missing_names = [n for n, ok in (("DK", has_dk), ("Pikkit", has_pk)) if not ok]
            reasons.append(f"{'/'.join(missing_names)} splits not available yet — will try to fix soon.")
            missing_searchable = True
        return reasons[:3], bool(missing_searchable and not is_final)

    # Major US Team Sports (NFL, NBA, NHL, MLB, CFB, CBB, WNBA)
    if not has_dk:
        if is_swac_or_low_major:
            reasons.append("DK doesn't have split data on SWAC / MEAC or extra-board matchups.")
        elif _log_has_error("update_dk_circa_browser.log"):
            reasons.append("Watchdog: DK/Circa browser feed reported an error — auto-recovering.")
            missing_searchable = True
        else:
            reasons.append("DK splits not available yet — could be an extra-board game or naming mismatch (will try to fix soon).")
            missing_searchable = True
    elif not has_circa and sp3 in ("CBB", "CFB"):
        if is_swac_or_low_major:
            reasons.append("Circa doesn't post handle splits on SWAC / extra-board games.")
        else:
            missing_searchable = True

    still_missing = []
    if not has_covers:
        still_missing.append("Covers")
        missing_searchable = True
    if not has_pk:
        still_missing.append("Pikkit")
        missing_searchable = True
    if not has_sbd:
        still_missing.append("SBD")
        missing_searchable = True
    if not has_pp:
        still_missing.append("PlayerProps")
        missing_searchable = True

    if still_missing:
        if len(still_missing) <= 3:
            reasons.append(
                f"{', '.join(still_missing)} not available yet — will try to fix soon."
            )
        else:
            reasons.append(
                f"{len(still_missing)} feeds ({', '.join(still_missing[:3])}…) not matched yet — will try to fix soon."
            )

    # Even on finished historical games, show reasons if feeds were missing; show live search button when any feed is missing
    return reasons[:3], bool(missing_searchable)


def normalize_board_row(raw):
    markets = [build_market(raw, spec) for spec in MARKET_SPECS]
    source_badges = []
    for market in markets:
        for source in market["sources"]:
            if source["label"] not in source_badges:
                source_badges.append(source["label"])
    missing_feed_reasons, show_search_matching_btn = diagnose_missing_book_feeds(raw, source_badges)

    row_date = raw.get("date")
    if isinstance(row_date, str):
        try:
            row_date = datetime.fromisoformat(row_date[:19])
        except Exception:
            pass
    if hasattr(row_date, "date"):
        date_value = row_date.date()
    elif isinstance(row_date, date):
        date_value = row_date
    else:
        date_value = row_date

    raw_away_score = raw.get("away_score")
    raw_home_score = raw.get("home_score")
    is_final = bool(raw.get("is_final"))
    has_scores = raw_away_score is not None and raw_home_score is not None
    is_future = False
    if isinstance(row_date, datetime):
        now_dt = datetime.now(row_date.tzinfo) if row_date.tzinfo else datetime.now()
        is_future = (row_date > now_dt + timedelta(minutes=5))
    status_low = str(raw.get("status") or "").lower().strip()
    is_live = (not is_final) and ((has_scores and not is_future) or status_low in ("inprogress", "halftime", "live") or bool(raw.get("live_clock")))

    raw_sport = (raw.get("sport") or "").upper().strip()
    is_mma = raw_sport in ("UFC", "MMA")
    is_tennis = raw_sport in ("TEN", "TENNIS") or raw_sport.startswith("TEN")

    def _format_display_score(val):
        if val is None:
            return None
        try:
            f_val = float(val)
            if is_mma:
                formatted = f"{f_val:.2f}"
                if formatted.endswith(".00"):
                    return f"{f_val:.1f}"
                elif formatted.endswith("0"):
                    return formatted[:-1]
                return formatted
            return str(int(round(f_val)))
        except (ValueError, TypeError):
            return str(val)

    def _format_sets_score(val):
        if val is None:
            return None
        try:
            return str(int(round(float(val))))
        except (ValueError, TypeError):
            return str(val)

    def _safe_money_float(val):
        if val is None:
            return 0.0
        if isinstance(val, (int, float)):
            return float(val)
        try:
            s = str(val).replace("$", "").replace(",", "").strip()
            return float(s) if s else 0.0
        except (ValueError, TypeError):
            return 0.0

    def _clean_team_name(val):
        if not val:
            return ""
        s = str(val)
        s = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s{2,}", " ", s)
        return s.strip()

    away_clean = _clean_team_name(raw.get("away_team")) or "Away"
    home_clean = _clean_team_name(raw.get("home_team")) or "Home"
    away_short = away_clean.split()[0] if away_clean else "Away"
    home_short = home_clean.split()[0] if home_clean else "Home"

    # Compute Fading Degen Boost (FDB) from JuiceReel sharpmush_jc / best_pct_jc / worst_pct_jc
    def _safe_float(v):
        if v is None:
            return None
        try:
            return float(v)
        except (ValueError, TypeError):
            return None

    sm_sp = _safe_float(raw.get("sharpmush_jc"))
    sm_ml = _safe_float(raw.get("sharpmush_jc_ml"))
    sm_tot = _safe_float(raw.get("sharpmush_jc_t"))

    fdb_candidates = []
    if sm_sp is not None:
        target = home_short if sm_sp >= 0 else away_short
        best_v = _safe_float(raw.get("best_pct_jc"))
        worst_v = _safe_float(raw.get("worst_pct_jc"))
        fdb_candidates.append(("SP", target, abs(sm_sp), sm_sp, best_v, worst_v))
    if sm_ml is not None:
        target = f"{home_short} ML" if sm_ml >= 0 else f"{away_short} ML"
        best_v = _safe_float(raw.get("best_pct_jc_ml"))
        worst_v = _safe_float(raw.get("worst_pct_jc_ml"))
        fdb_candidates.append(("ML", target, abs(sm_ml), sm_ml, best_v, worst_v))
    if sm_tot is not None:
        target = "Over" if sm_tot >= 0 else "Under"
        best_v = _safe_float(raw.get("best_pct_jc_t"))
        worst_v = _safe_float(raw.get("worst_pct_jc_t"))
        fdb_candidates.append(("TOT", target, abs(sm_tot), sm_tot, best_v, worst_v))

    has_fdb = len(fdb_candidates) > 0
    fdb_max_abs = None
    fdb_delta = ""
    fdb_label = ""
    fdb_style = ""
    fdb_label_color = ""
    fdb_tooltip = ""

    if has_fdb:
        fdb_candidates.sort(key=lambda x: x[2], reverse=True)
        top_mkt, top_target, top_abs, top_signed, top_best, top_worst = fdb_candidates[0]
        fdb_max_abs = round(top_abs, 1)
        fdb_delta = f"FDB +{top_abs:.0f}%"
        fdb_label = f"Fading Degen Boost ({top_target} +{top_abs:.0f}%)" if top_abs >= 1.0 else "Fading Degen Boost (Neutral)"

        if top_abs >= 12.0:
            fdb_style = "background: rgba(34, 197, 94, 0.22); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.5); font-weight: 800; font-size: 11px; padding: 1px 6px; border-radius: 4px; display: inline-block;"
            fdb_label_color = "#4ade80"
        elif top_abs >= 6.0:
            fdb_style = "background: rgba(234, 179, 8, 0.22); color: #facc15; border: 1px solid rgba(234, 179, 8, 0.5); font-weight: 800; font-size: 11px; padding: 1px 6px; border-radius: 4px; display: inline-block;"
            fdb_label_color = "#facc15"
        elif top_abs >= 3.0:
            fdb_style = "background: rgba(56, 189, 248, 0.2); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.45); font-weight: 800; font-size: 11px; padding: 1px 6px; border-radius: 4px; display: inline-block;"
            fdb_label_color = "#38bdf8"
        else:
            fdb_style = "background: rgba(148, 163, 184, 0.15); color: #94a3b8; border: 1px solid rgba(148, 163, 184, 0.3); font-weight: 700; font-size: 11px; padding: 1px 6px; border-radius: 4px; display: inline-block;"
            fdb_label_color = "#94a3b8"

        tip_parts = ["Syndicate 2 Fading Degen Boost (Sharps % minus Mush/Degen %):"]
        for m_lbl, tgt, m_abs, m_sig, b_v, w_v in fdb_candidates:
            bw_str = f" (Best: {b_v:.0f}% vs Degen: {w_v:.0f}%)" if (b_v is not None and w_v is not None) else ""
            tip_parts.append(f"• {m_lbl}: {tgt} +{m_abs:.0f}%{bw_str}")
        jc_vol = _safe_money_float(raw.get("total_wagered_jc"))
        if jc_vol > 0:
            tip_parts.append(f"• Syndicate 2 Volume: {_format_money(jc_vol)}")
        fdb_tooltip = "\n".join(tip_parts)

    row_dict = {
        "id": raw.get("id"),
        "date": date_value,
        "raw_date": row_date,
        "date_label": date_value.strftime("%b %-d") if hasattr(date_value, "strftime") else date_value,
        "time_label": row_date.strftime("%-I:%M %p") if hasattr(row_date, "strftime") else "",
        "sport": raw.get("sport") or "",
        "sport_prefix": (raw.get("sport") or "")[:3].upper(),
        "is_tennis": is_tennis,
        "away_team": away_clean,
        "home_team": home_clean,
        "rot": raw.get("rot"),
        "dk_id": raw.get("dk_id"),
        "pk_id": raw.get("pk_id"),
        "jc_id": raw.get("jc_id"),
        "tickets_pk": raw.get("tickets_pk"),
        "raw_wager_sum": _safe_money_float(raw.get("wager_sum")),
        "raw_total_wagered_pk": _safe_money_float(raw.get("total_wagered_pk")),
        "raw_total_wagered_jc": _safe_money_float(raw.get("total_wagered_jc")),
        "total_wagered_jc": _format_money(raw.get("total_wagered_jc")),
        "has_fdb": has_fdb,
        "fdb_max_abs": fdb_max_abs,
        "fdb_delta": fdb_delta,
        "fdb_label": fdb_label,
        "fdb_style": fdb_style,
        "fdb_label_color": fdb_label_color,
        "fdb_tooltip": fdb_tooltip,
        "volume_glow_class": "volume-glow-1m" if max(_safe_money_float(raw.get("total_wagered_pk")), _safe_money_float(raw.get("wager_sum")), _safe_money_float(raw.get("total_wagered_jc"))) >= 1000000.0 else ("volume-glow-100k" if max(_safe_money_float(raw.get("total_wagered_pk")), _safe_money_float(raw.get("wager_sum")), _safe_money_float(raw.get("total_wagered_jc"))) >= 100000.0 else ("volume-glow-30k" if max(_safe_money_float(raw.get("total_wagered_pk")), _safe_money_float(raw.get("wager_sum")), _safe_money_float(raw.get("total_wagered_jc"))) >= 30000.0 else "volume-glow-none")),
        "markets": markets,
        "source_badges": source_badges,
        "missing_feed_reasons": missing_feed_reasons,
        "show_search_matching_btn": show_search_matching_btn,
        "total_wagered_pk": _format_money(raw.get("total_wagered_pk")),
        "num_bets_pk": _format_count(raw.get("num_bets_pk")),
        "best_signal": best_signal(markets),
        "mobile_default_market": best_signal(markets).get("market_key") or "spread",
        "is_final": is_final,
        "status": (raw.get("status") or "").lower(),
        "status_updated_at": raw.get("status_updated_at"),
        "is_overtime": bool(raw.get("is_overtime")),
        "is_neutral_site": bool(raw.get("is_neutral_site")),
        "is_live": is_live,
        "has_scores": has_scores,
        "away_score": _format_display_score(raw_away_score),
        "home_score": _format_display_score(raw_home_score),
        "away_sets": _format_sets_score(raw.get("away_reg_score")),
        "home_sets": _format_sets_score(raw.get("home_reg_score")),
        "raw_away_score": raw_away_score,
        "raw_home_score": raw_home_score,
        "cover": raw.get("cover"),
        "cover_ml": raw.get("cover_ml"),
        "cover_t": raw.get("cover_t"),
        "home_reg_score": raw.get("home_reg_score"),
        "away_reg_score": raw.get("away_reg_score"),
        "close_ml_pk": raw.get("close_ml_pk"),
        "line_moneyline_dk": raw.get("line_moneyline_dk"),
        "close_ml": raw.get("close_ml"),
        "close_spread_pk": raw.get("close_spread_pk"),
        "close_total_pk": raw.get("close_total_pk"),
        "live_clock": raw.get("live_clock") if not is_final else None,
        "trending_total": raw.get("trending_total"),
        "trending_to": raw.get("trending_to") or (f"Trending to {int(float(raw['trending_total'])) if float(raw['trending_total']) % 1 == 0 else float(raw['trending_total'])}" if raw.get("trending_total") is not None else None),
        "covers_cover_by": raw.get("covers_cover_by"),
        "covers_matchup_url": raw.get("covers_matchup_url"),
        "raw": raw,
    }
    balance_row_market_notes([row_dict])
    return row_dict


def is_actionable_game(r, window_minutes=30, now=None):
    """
    Checks if a board row qualifies as an actionable game starting within window_minutes
    using the exact criteria from check_starting_soon_alerts.py:
    1. Not final and starts between (now - 2 min) and (now + window_minutes).
    2. Excludes Boxing/Combat/CBASE sports.
    3. Requires Pikkit data present (pk_id, tickets_pk, or total_wagered_pk).
    4. Minimum $30,000 volume ($15,000 for Tennis; no volume threshold for Soccer).
    5. Meets at least one alert trigger:
       - Side avg gap per source > 25.0%
       - Total avg gap per source > 17.5%
       - Team Total avg gap per source > 35.0%
       - Individual Spread gap >= 74
       - Individual Moneyline gap >= 74
       - Unanimous VSiN pick + high gap (>50 indiv or >75 combined side/tt)
    """
    if r.get("is_final"):
        return False

    sport_prefix = (r.get("sport_prefix") or "SPORTS").upper()
    if sport_prefix in ("BOX", "BOXING", "CBASE"):
        return False

    is_soccer = sport_prefix in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_prefix.startswith("SOC")
    is_tennis = sport_prefix in ("TEN", "TENNIS", "ATP", "WTA") or sport_prefix.startswith("TEN")
    is_cbb = sport_prefix in ("CBB", "NCAAB", "COLLEGE_BASKETBALL", "COLLEGE-BASKETBALL") or sport_prefix.startswith(("CBB", "NCAAB"))

    # Timing check if date is a datetime
    raw_dt = r.get("raw_date")
    if window_minutes is not None and isinstance(raw_dt, datetime):
        if now is None:
            now = timezone.now()
        if timezone.is_naive(now) and timezone.is_aware(raw_dt):
            now = timezone.make_aware(now, raw_dt.tzinfo)
        elif timezone.is_aware(now) and timezone.is_naive(raw_dt):
            raw_dt = timezone.make_aware(raw_dt, now.tzinfo)

        start_threshold = now - timedelta(minutes=2)
        end_threshold = now + timedelta(minutes=window_minutes)
        if not (start_threshold <= raw_dt <= end_threshold):
            return False

    dt_eval = evaluate_decision_tree_game(r, ruleset="default", min_sources=2)
    has_cbb_dt_edge = is_cbb and any(
        p.get("is_cbb_dt") or p.get("leaf_id") == "PP_CBB_PKvsPPDog"
        for p in dt_eval.get("plays", [])
    )

    if not is_soccer and not has_cbb_dt_edge:
        # Pikkit check
        has_pikkit = bool(
            r.get("pk_id")
            or r.get("tickets_pk")
            or (r.get("raw_total_wagered_pk", 0) > 0)
        )
        if not has_pikkit:
            return False

        # Volume check: >= $15,000 for Tennis, >= $30,000 for other sports (no threshold for Soccer or CBB DT leaves)
        raw_vol = float(r.get("raw_wager_sum") or 0.0)
        pk_vol = float(r.get("raw_total_wagered_pk") or 0.0)
        min_vol_threshold = 15000.0 if is_tennis else 30000.0
        if max(raw_vol, pk_vol) < min_vol_threshold:
            return False

    markets = {m["key"]: m for m in r.get("markets", [])}
    spread_m = markets.get("spread")
    ml_m = markets.get("moneyline")
    total_m = markets.get("total")

    sp_src = spread_m.get("source_count", 0) if spread_m else 0
    ml_src = ml_m.get("source_count", 0) if ml_m else 0
    tot_src = total_m.get("source_count", 0) if total_m else 0

    sp_gap = spread_m.get("combined_gap") if (spread_m and sp_src >= 2) else None
    ml_gap = ml_m.get("combined_gap") if (ml_m and ml_src >= 2) else None
    tot_gap = total_m.get("combined_gap") if (total_m and tot_src >= 2) else None

    side_sources = max(sp_src, ml_src)
    total_sources = tot_src
    tt_sources = max(sp_src, ml_src, tot_src)

    combined_side_gap = (sp_gap or 0) + (ml_gap or 0) if (sp_gap is not None or ml_gap is not None) else None
    side_avg = abs(combined_side_gap) / side_sources if (combined_side_gap is not None and side_sources >= 2) else 0.0
    tot_avg = abs(tot_gap) / total_sources if (tot_gap is not None and total_sources >= 2) else 0.0

    combined_tt_gap = (abs(combined_side_gap or 0) + abs(tot_gap or 0)) if (combined_side_gap is not None or tot_gap is not None) else 0.0
    tt_avg = combined_tt_gap / tt_sources if tt_sources >= 2 else 0.0

    # Soccer Moneyline trigger (abs(gap) >= 25)
    if is_soccer and ml_m:
        soc_ml_gap = ml_m.get("combined_gap")
        if soc_ml_gap is not None and abs(soc_ml_gap) >= 25:
            return True

    # Soccer Spread trigger (abs(gap) >= 25)
    if is_soccer and spread_m:
        soc_sp_gap = spread_m.get("combined_gap")
        if soc_sp_gap is not None and abs(soc_sp_gap) >= 25:
            return True

    # Soccer Total trigger (abs(gap) >= 25)
    if is_soccer and total_m:
        soc_tot_gap = total_m.get("combined_gap")
        if soc_tot_gap is not None and abs(soc_tot_gap) >= 25:
            return True

    # Trigger 0: Decision Tree optimal play (min 2 sources)
    dt_eval = evaluate_decision_tree_game(r, ruleset="default", min_sources=2)
    if dt_eval.get("qualifies"):
        return True

    # Trigger 1: Side avg > 25.0 (min 2 sources)
    if combined_side_gap is not None and side_sources >= 2 and side_avg > 25.0:
        return True

    # Trigger 2: Total avg > 17.5 (min 2 sources)
    if tot_gap is not None and total_sources >= 2 and tot_avg > 17.5:
        return True

    # Trigger 3: TT avg > 35.0 (min 2 sources)
    if combined_tt_gap > 0 and tt_sources >= 2 and tt_avg > 35.0:
        return True

    # Trigger 4: Individual Spread gap >= 74 (min 2 sources)
    if sp_gap is not None and sp_src >= 2 and abs(sp_gap) >= 74:
        return True

    # Trigger 5: Individual Moneyline gap >= 74 (min 2 sources)
    if ml_gap is not None and ml_src >= 2 and abs(ml_gap) >= 74:
        return True

    # Trigger 6: Unanimous VSiN pick + high gap (min 2 sources)
    for m_key, m_obj in markets.items():
        if not m_obj:
            continue
        m_src = m_obj.get("source_count", 0)
        if m_src < 2:
            continue
        v_side = m_obj.get("vsin_consensus_side")
        is_disagree = m_obj.get("vsin_disagreement")
        if v_side and not is_disagree:
            m_gap = m_obj.get("combined_gap")
            gap_mag = abs(m_gap) if m_gap is not None else 0.0
            if gap_mag > 50:
                return True
            if m_key in ("spread", "moneyline") and combined_side_gap is not None and abs(combined_side_gap) > 75:
                return True
            if m_key == "total" and combined_tt_gap > 75:
                return True

    return False


# lm_*_change_pk columns are PERCENT (12.5 = +12.5% change in the tracked price). Spread moves at or
# above this get the big-move highlight on the board / historical board.
LM_BIG_MOVE_PCT = 20.0


def _lm_side_name(raw, market_key, lm_pct):
    """Side the line moved toward: lm > 0 is Home / Over, lm < 0 is Away / Under."""
    if lm_pct is None or lm_pct == 0:
        return ""
    if market_key == "total":
        return "Over" if lm_pct > 0 else "Under"
    team = raw.get("home_team") if lm_pct > 0 else raw.get("away_team")
    team = str(team or "").strip()
    if not team:
        return "Home" if lm_pct > 0 else "Away"
    return team.split()[-1] if len(team) > 14 else team


# Empirical Circa Sharp Wall (|gap| >= 25%) win rates computed across Betsy's historical DB
_CIRCA_WALL_EMPIRICAL_RATES = {
    ("NBA", "total", True): "60.6%",
    ("NBA", "total", False): "54.4%",
    ("NBA", "spread", True): "51.6%",
    ("NBA", "spread", False): "49.3%",
    ("WNB", "spread", True): "64.2%",
    ("WNB", "spread", False): "64.2%",
    ("WNB", "total", True): "54.9%",
    ("WNB", "total", False): "54.9%",
    ("CFB", "spread", True): "55.6%",
    ("CFB", "spread", False): "50.3%",
    ("CFB", "total", True): "51.1%",
    ("CFB", "total", False): "47.8%",
    ("NFL", "spread", True): "53.3%",
    ("NFL", "spread", False): "48.1%",
    ("NFL", "total", True): "53.4%",
    ("NFL", "total", False): "53.4%",
    ("CBB", "total", True): "52.2%",
    ("CBB", "total", False): "52.2%",
    ("CBB", "spread", True): "49.4%",
    ("CBB", "spread", False): "49.4%",
    ("MLB", "total", True): "50.7%",
    ("MLB", "total", False): "50.1%",
    ("MLB", "spread", True): "48.8%",
    ("MLB", "spread", False): "48.8%",
    ("NHL", "total", True): "48.8%",
    ("NHL", "total", False): "48.3%",
    ("NHL", "spread", True): "34.7%",
    ("NHL", "spread", False): "34.7%",
}


def _build_market_pattern_info(
    raw: dict,
    market_key: str,
    sources: list,
    combined_gap,
    avg_gap,
    lm_pct,
    is_public_rlm: bool,
    retail_pub_pct,
    retail_pub_side,
    left_side_short: str,
    right_side_short: str,
    line_value,
    display_line_label: str,
    sharp_pick=None,
) -> dict:
    """
    Synthesizes a concise, empirically grounded market-microstructure archetype + comment
    for a board square (Spread, Moneyline, Total), returning:
      {"key": str, "title": str, "note": str, "side": Optional[str]}
    """
    sport_raw = str(raw.get("sport") or "").strip().upper()
    sp3 = sport_raw[:3] or "PRO"
    sport_disp = "WNBA" if sp3 == "WNB" else (sport_raw if len(sport_raw) <= 4 else sp3)
    mkt_disp = "totals" if market_key == "total" else ("spreads" if market_key == "spread" else "moneylines")

    def _side_code_for_sign(is_neg: bool) -> str:
        if market_key == "total":
            return "under" if is_neg else "over"
        return "away" if is_neg else "home"

    if not sources:
        return {
            "key": "splits_pending",
            "title": f"{sport_disp} Splits Pending",
            "note": "⏳ Splits pending from book feeds — line posted, check back closer to game time.",
            "side": sharp_pick,
        }

    if len(sources) == 1:
        s0 = sources[0]
        return {
            "key": "single_book",
            "title": f"{sport_disp} Early Single-Book Read",
            "note": f"📡 Early 1-book read ({s0.get('label', 'Book')}) — waiting on cross-book splits to confirm directional edge.",
            "side": sharp_pick,
        }

    by_key = {s.get("key"): s for s in sources if s.get("key")}
    circa = by_key.get("circa")
    pikkit = by_key.get("pikkit")
    dk = by_key.get("dk")

    def _side_for_gap(g_val: float) -> str:
        return left_side_short if g_val < 0 else right_side_short

    # 1. NHL Totals special historical pattern: 1P Over + Full-Game Under vs synchronized Over
    if sp3 == "NHL" and market_key == "total":
        cg = float(combined_gap or 0.0)
        circa_g = float(circa["gap"]) if (circa and circa.get("gap") is not None) else 0.0
        pk_g = float(pikkit["gap"]) if (pikkit and pikkit.get("gap") is not None) else 0.0
        if (retail_pub_side == "right" and (retail_pub_pct or 0) >= 58 and (cg <= -14.0 or circa_g <= -18.0)):
            return {
                "key": "nhl_1p_over_fg_under",
                "title": "NHL 1P Over + Full-Game Under Pattern",
                "note": (
                    f"🏒 NHL Totals pattern: {retail_pub_pct}% retail Over tickets met by sharp Under handle — "
                    f"looks like a 1P Over + Full-Game Under setup when comparing historical comps."
                ),
                "side": "under",
            }
        if cg >= 28.0 and (circa_g >= 15.0 or pk_g >= 15.0):
            return {
                "key": "nhl_sync_over",
                "title": "NHL Synchronized Sharp Over Pattern",
                "note": (
                    "🏒 NHL Totals pattern: Synchronized sharp Over handle across books — "
                    "historically favors 1P Over & full-game 60-min Over pace."
                ),
                "side": "over",
            }

    # 2. Heavy Moneyline Chalk Distortion (`|ML| >= 400`)
    if market_key == "moneyline" and line_value is not None:
        try:
            ml_f = abs(float(line_value))
            if ml_f >= 400:
                return {
                    "key": "heavy_ml_chalk",
                    "title": f"{sport_disp} Heavy Moneyline Chalk (400+)",
                    "note": (
                        f"💡 Heavy {display_line_label} ML price: a handful of dog slips skew cash % sharply — "
                        f"cross-check Spread & Team Total rather than raw ML %."
                    ),
                    "side": sharp_pick,
                }
        except (ValueError, TypeError):
            pass

    # 3. Sharp-vs-Sharp Tug-of-War (Circa vs Pikkit/DK opposing >= 18% each)
    if circa and circa.get("gap") is not None and abs(float(circa["gap"])) >= 18.0:
        cg_circa = float(circa["gap"])
        for opp_s in (pikkit, dk):
            if opp_s and opp_s.get("gap") is not None and abs(float(opp_s["gap"])) >= 18.0:
                opp_g = float(opp_s["gap"])
                if (cg_circa < 0) != (opp_g < 0):
                    return {
                        "key": "sharp_tug_of_war",
                        "title": f"{sport_disp} Circa vs Market Tug-of-War",
                        "note": (
                            f"⚔️ Sharp tug-of-war: Circa leans {_side_for_gap(cg_circa)} while {opp_s['label']} "
                            f"backs {_side_for_gap(opp_g)} — split rooms, look for a 💎 live entry."
                        ),
                        "side": _side_code_for_sign(cg_circa < 0),
                    }

    # 4. Circa Sharp Wall (`|Circa gap| >= 24%`) with empirical sport %
    if circa and circa.get("gap") is not None and abs(float(circa["gap"])) >= 24.0 and market_key in ("spread", "total"):
        cg_circa = float(circa["gap"])
        circa_side = _side_for_gap(cg_circa)
        wall_side_code = _side_code_for_sign(cg_circa < 0)
        aligned = bool(combined_gap is not None and abs(float(combined_gap)) >= 50.0 and (float(combined_gap) < 0) == (cg_circa < 0))
        emp_pct = _CIRCA_WALL_EMPIRICAL_RATES.get((sp3, market_key, aligned)) or _CIRCA_WALL_EMPIRICAL_RATES.get((sp3, market_key, False))
        pct_tag = circa.get("cas_short_pct", "").split(" ")[0]
        pct_paren = f" ({pct_tag})" if pct_tag else ""
        if sp3 == "CBB" and market_key == "spread":
            dk_ok = bool(dk and dk.get("gap") is not None and (float(dk["gap"]) < 0) == (cg_circa < 0) and abs(float(dk["gap"])) >= 10.0)
            pk_ok = bool(pikkit and pikkit.get("gap") is not None and (float(pikkit["gap"]) < 0) == (cg_circa < 0) and abs(float(pikkit["gap"])) >= 5.0)
            if dk_ok and pk_ok:
                return {
                    "key": "circa_sharp_wall",
                    "title": "CBB Circa + DK + Pikkit Aligned Spread Wall",
                    "note": f"🧱 Circa Sharp Wall on {circa_side}{pct_paren}: solo CBB walls are 49.4%, but jump to 64.8% with DK + Pikkit aligned here.",
                    "side": wall_side_code,
                }
            return {
                "key": "circa_sharp_wall",
                "title": "CBB Solo Circa Spread Wall",
                "note": f"🧱 Circa Sharp Wall on {circa_side}{pct_paren}: solo CBB spread walls are {emp_pct or '49.4%'} — best paired with DK + Pikkit.",
                "side": wall_side_code,
            }
        if sp3 == "NHL" and market_key == "spread":
            return {
                "key": "circa_sharp_wall",
                "title": "NHL Circa Puck-Line Wall",
                "note": f"🧱 Circa puck-line wall on {circa_side}{pct_paren}: {emp_pct or '34.7%'} ATS due to ±1.5 juice — prefer ML or 60-min regulation.",
                "side": wall_side_code,
            }
        if emp_pct:
            align_txt = " when multi-book aligned" if aligned else ""
            return {
                "key": "circa_sharp_wall",
                "title": f"{sport_disp} Circa Sharp Wall ({market_key.title()})",
                "note": f"🧱 Looks like a Circa Sharp Wall on {circa_side}{pct_paren} — those hit {emp_pct} in {sport_disp} {mkt_disp}{align_txt}.",
                "side": wall_side_code,
            }

    # 5. CBB 150+ High-Tempo Under Profile
    if sp3 == "CBB" and market_key == "total" and line_value is not None and combined_gap is not None:
        try:
            if float(line_value) >= 150.0 and float(combined_gap) <= -40.0:
                pub_txt = f" against {retail_pub_pct}% Over tickets" if (retail_pub_side == "right" and retail_pub_pct) else ""
                return {
                    "key": "cbb_150_under",
                    "title": "CBB 150+ High-Tempo Sharp Under",
                    "note": f"🏀 High-tempo 150+ CBB total drawing multi-book Under money{pub_txt} (58.9% historical Under rate).",
                    "side": "under",
                }
        except (ValueError, TypeError):
            pass

    # 6. Undecided Market (`|combined_gap| <= 24`) — Check for a 💎 Diamond in the Rough!
    cg_abs = abs(float(combined_gap)) if combined_gap is not None else 0.0
    valid_gaps = [s for s in sources if s.get("gap") is not None]
    if cg_abs <= 24.0:
        top_outlier = max(valid_gaps, key=lambda x: abs(float(x["gap"])), default=None)
        if top_outlier and abs(float(top_outlier["gap"])) >= 20.0:
            og = float(top_outlier["gap"])
            rlm_sfx = " + RLM" if is_public_rlm else ""
            return {
                "key": "diamond_in_rough",
                "title": f"{sport_disp} Undecided Market — 💎 Diamond in the Rough",
                "note": (
                    f"💎 Looks like a very undecided market overall, but {top_outlier['label']} "
                    f"({og:+.0f}% gap{rlm_sfx}) could be a diamond in the rough on {_side_for_gap(og)}."
                ),
                "side": _side_code_for_sign(og < 0),
            }
        if is_public_rlm and lm_pct is not None:
            lm_f = float(lm_pct)
            lm_side = left_side_short if lm_f < 0 else right_side_short
            return {
                "key": "diamond_in_rough",
                "title": f"{sport_disp} Undecided Splits + RLM 💎 Setup",
                "note": (
                    f"💎 Very undecided split totals, but {lm_f:+.1f}% RLM steaming toward "
                    f"{lm_side} hints at a quiet diamond in the rough."
                ),
                "side": _side_code_for_sign(lm_f < 0),
            }
        return {
            "key": "undecided_flat",
            "title": f"{sport_disp} Undecided Two-Way Market",
            "note": (
                f"⚖️ Very undecided market across {len(sources)} books — tight two-way split, "
                f"check 1H/Team Total derivatives for a 💎 in the rough."
            ),
            "side": sharp_pick or _side_code_for_sign(float(combined_gap or 0.0) < 0),
        }

    # 7. Unanimous / Multi-Book Sharp Sweep (`>= 4` books leaning same direction)
    sharp_dir_left = float(combined_gap) < 0
    same_dir_books = [
        s for s in valid_gaps
        if float(s["gap"]) != 0 and ((float(s["gap"]) < 0) == sharp_dir_left)
    ]
    sharp_target = left_side_short if sharp_dir_left else right_side_short
    rlm_clause = " backed by RLM" if is_public_rlm else ""
    if len(same_dir_books) >= 4 and cg_abs >= 55.0:
        return {
            "key": "multi_book_wall",
            "title": f"{sport_disp} Multi-Book Sharp Wall ({market_key.title()})",
            "note": (
                f"🔥 {len(same_dir_books)}-book sharp wall on {sharp_target}{rlm_clause} "
                f"(Tot {float(combined_gap):+.0f}) — broad cross-market handle agreement."
            ),
            "side": _side_code_for_sign(sharp_dir_left),
        }

    # 8. Clean directional read for standard moderate leans
    avg_str = f"{float(avg_gap):+.1f}/src" if avg_gap is not None else ""
    return {
        "key": "directional_lean",
        "title": f"{sport_disp} Directional Multi-Book Lean ({market_key.title()})",
        "note": (
            f"📊 Directional {len(same_dir_books)}/{len(sources)}-book lean toward {sharp_target}"
            f"{f' ({avg_str})' if avg_str else ''}{rlm_clause} — compare against live/1H price."
        ),
        "side": _side_code_for_sign(sharp_dir_left),
    }


def _build_market_pattern_note(*args, **kwargs) -> str:
    return _build_market_pattern_info(*args, **kwargs).get("note", "")


def estimate_market_card_height(row: dict, market: dict) -> int:
    """
    Estimates the natural rendered vertical height (px) of a `.market-card` BEFORE adding
    `.market-pattern-note`, used so `balance_row_market_notes` only attaches visible text
    comments to shorter sibling boxes that have room to balance row heights.
    """
    h = 88  # header + 3-col bottom button bar
    if market.get("dt_leaf_badge") or market.get("combined_badge"):
        h += 34
    if row.get("is_live"):
        if market.get("has_live_odds"):
            h += 18
        if market.get("current_points_label"):
            h += 18
        if market.get("live_cover_label") or market.get("pace_status_label"):
            h += 24
    left_txt = str(market.get("retail_avg_label") or market.get("pressure_label") or "")
    right_txt = str(market.get("lm_box_label") or f"{market.get('source_count', 0)} sources")
    if market.get("lm_box_label") and (len(left_txt) + len(right_txt) >= 38):
        h += 42
    else:
        h += 22
    srcs = market.get("sources") or []
    h += (len(srcs) * 26) if srcs else 22
    return h


def estimate_game_cell_height(row: dict) -> int:
    """Estimates the rendered vertical height (px) of the left `td.game-cell` column."""
    h = 148
    if row.get("health_diff") is not None:
        h += 22
    if row.get("has_fdb"):
        h += 22
    reasons = row.get("missing_feed_reasons") or []
    if reasons or row.get("show_search_matching_btn"):
        h += 16 + len(reasons) * 18 + (28 if row.get("show_search_matching_btn") else 0)
    non_prop = [p for p in (row.get("vsin_picks") or []) if not p.get("is_prop")]
    if non_prop:
        h += min(125, 24 + len(non_prop) * 24)
    return h


def balance_row_market_notes(rows):
    """
    Decides per row which `.market-card` squares have vertical slack (`>= 40px`) relative
    to the tallest sibling market / game cell in that row so `show_pattern_note` fills
    shorter boxes without ever inflating the tallest box in the row.
    """
    if not rows:
        return rows
    for row in rows:
        markets = row.get("markets") or []
        if not markets:
            continue
        heights = [estimate_market_card_height(row, m) for m in markets]
        row_target_h = max(max(heights), estimate_game_cell_height(row))
        for m, h in zip(markets, heights):
            slack = row_target_h - h
            m["estimated_height_px"] = h
            m["height_slack_px"] = slack
            m["show_pattern_note"] = bool(m.get("pattern_note") and slack >= 40)
    return rows


def build_market(raw, spec):
    sources = []
    gaps = []
    raw_sport = (raw.get("sport") or "").upper().strip()
    is_ten_or_soc = raw_sport in ("TEN", "TENNIS", "SOC", "SOCCER") or raw_sport.startswith(("TEN", "SOC"))
    for key, label, tickets_field, cash_field, invert in spec["sources"]:
        if key == "pp" and is_ten_or_soc:
            continue
        tickets = normalize_percentage(raw.get(tickets_field), invert)
        cash = normalize_percentage(raw.get(cash_field), invert)
        if tickets is None and cash is None:
            continue
        # Skip PlayerProps when redundant with DraftKings (within 1% on both tickets and cash)
        if key == "pp":
            dk_existing = next((s for s in sources if s.get("key") == "dk"), None)
            if (
                dk_existing
                and dk_existing.get("tickets") is not None
                and dk_existing.get("cash") is not None
                and tickets is not None
                and cash is not None
                and abs(float(tickets) - float(dk_existing["tickets"])) <= 1.0
                and abs(float(cash) - float(dk_existing["cash"])) <= 1.0
            ):
                continue
        # Eliminate placeholder 0%/0% on spreads and totals (means no split data yet).
        if key in ("dk", "circa", "covers", "sbd", "pp", "action") and spec.get("key") in ("spread", "total"):
            if tickets == 0 and cash == 0:
                continue
        gap = compute_gap(
            tickets,
            cash,
            cash_minus_tickets=spec.get("cash_minus_tickets", False),
        )
        if gap is not None:
            gaps.append(gap)
        sources.append(
            {
                "key": key,
                "label": label,
                "tickets": tickets,
                "tickets_label": _format_percent(tickets),
                "cash": cash,
                "cash_label": _format_percent(cash),
                "gap": gap,
                "bar_width": bar_width(gap),
                "bar_color": bar_color(gap),
                "gap_label": _format_gap(gap),
                "level": signal_level(gap),
            }
        )

    combined_gap = _clean_number(sum(gaps)) if gaps else None
    avg_gap = round(combined_gap / len(gaps), 1) if gaps else None
    line_value = first_present(raw, spec["line_fields"], spec.get("key"))
    sharp_pick = sharp_pick_for_market(spec["key"], combined_gap)
    winning_side = grade_market_outcome(raw, spec["key"], line_value)

    # Line movement percentage from Pikkit (relative to opener)
    market_key = spec.get("key")
    raw_lm = None
    if market_key == "spread":
        raw_lm = raw.get("lm_spread_change_pk")
    elif market_key == "total":
        raw_lm = raw.get("lm_total_change_pk")
    elif market_key == "moneyline":
        raw_lm = raw.get("lm_ml_change_pk")

    lm_pct = None
    lm_label = ""
    is_lm_highlight = False
    is_lm_big = False
    lm_big_note = ""
    lm_tooltip = ""

    if raw_lm is not None:
        try:
            lm_pct = float(raw_lm)
            sign = "+" if lm_pct > 0 else ""

            # 1. Glowing highlight: Line moved against the average public ticket percentage (< 50% tickets)
            if abs(lm_pct) >= 1.95 and sources:
                valid_tickets = [s["tickets"] for s in sources if s.get("tickets") is not None]
                if valid_tickets:
                    avg_tix = sum(valid_tickets) / len(valid_tickets)
                    if market_key == "total":
                        if avg_tix > 50 and lm_pct <= -1.95:
                            is_lm_highlight = True
                            lm_tooltip = f"🔥 Line moved {lm_pct:.1f}% Under against {avg_tix:.0f}% Over tickets"
                        elif avg_tix < 50 and lm_pct >= 1.95:
                            is_lm_highlight = True
                            lm_tooltip = f"🔥 Line moved +{lm_pct:.1f}% Over against {100-avg_tix:.0f}% Under tickets"
                    else:
                        # avg_tix is percentage of tickets on Away Team
                        # lm_pct > 0 means line moved toward Home
                        # lm_pct < 0 means line moved toward Away
                        if avg_tix > 50 and lm_pct >= 1.95:
                            is_lm_highlight = True
                            lm_tooltip = f"🔥 Line moved +{lm_pct:.1f}% Home against {avg_tix:.0f}% Away tickets"
                        elif avg_tix < 50 and lm_pct <= -1.95:
                            is_lm_highlight = True
                            lm_tooltip = f"🔥 Line moved {lm_pct:.1f}% Away against {100-avg_tix:.0f}% Home tickets"

            # 2. RLM text: RLM ONLY when line movement is in REVERSE direction of the sharp gap
            is_reverse_sharp_gap = False
            if combined_gap is not None and abs(combined_gap) >= 10 and abs(lm_pct) >= 1.95:
                if market_key == "total":
                    # combined_gap > 0 is Sharp Over, combined_gap < 0 is Sharp Under
                    if combined_gap > 0 and lm_pct <= -1.95:
                        is_reverse_sharp_gap = True
                        lm_tooltip = f"🔥 RLM: Line moved {lm_pct:.1f}% Under against Sharp Over lean (Gap {combined_gap:+d})"
                    elif combined_gap < 0 and lm_pct >= 1.95:
                        is_reverse_sharp_gap = True
                        lm_tooltip = f"🔥 RLM: Line moved +{lm_pct:.1f}% Over against Sharp Under lean (Gap {combined_gap:+d})"
                else:
                    # combined_gap > 0 is Sharp Home, combined_gap < 0 is Sharp Away
                    # lm_pct > 0 is Home, lm_pct < 0 is Away
                    if combined_gap > 0 and lm_pct <= -1.95:
                        is_reverse_sharp_gap = True
                        lm_tooltip = f"🔥 RLM: Line moved {lm_pct:.1f}% Away against Sharp Home lean (Gap {combined_gap:+d})"
                    elif combined_gap < 0 and lm_pct >= 1.95:
                        is_reverse_sharp_gap = True
                        lm_tooltip = f"🔥 RLM: Line moved +{lm_pct:.1f}% Home against Sharp Away lean (Gap {combined_gap:+d})"

            tag = "RLM" if is_reverse_sharp_gap else "LM"
            lm_side = _lm_side_name(raw, market_key, lm_pct)
            side_txt = f" → {lm_side}" if lm_side and abs(lm_pct) >= 0.05 else ""
            lm_label = (f"{sign}{lm_pct:.1f}% {tag}" if abs(lm_pct) >= 0.05 else f"0.0% {tag}") + side_txt

            # 3. Big spread move (>= 20% change in the tracked spread price). NBA preseason sample:
            #    following it went 11-6 ATS; when it ran AGAINST a 20+ Pikkit gap the line side went 5-1.
            if market_key == "spread" and abs(lm_pct) >= LM_BIG_MOVE_PCT:
                is_lm_big = True
                pk_src = next((s for s in sources if s.get("key") == "pikkit"), None)
                pk_gap = pk_src.get("gap") if pk_src else None
                if pk_gap is not None and abs(pk_gap) >= 20 and (pk_gap > 0) != (lm_pct > 0):
                    lm_big_note = f"vs Pikkit gap {pk_gap:+.0f}"
                big_tip = f"📈 Big spread move: {sign}{lm_pct:.1f}% toward {lm_side or ('Home' if lm_pct > 0 else 'Away')}"
                if lm_big_note:
                    big_tip += f" against Pikkit cash gap {pk_gap:+.0f}"
                lm_tooltip = f"{big_tip} | {lm_tooltip}" if lm_tooltip else big_tip

            if not lm_tooltip and lm_label:
                lm_tooltip = f"Pikkit line movement: {lm_label}"
        except (ValueError, TypeError):
            lm_pct = None
            lm_label = ""

    raw_line_label = _format_line(line_value, market_key=spec["key"])
    juice_fields = spec.get("juice_fields") or ()
    juice_value = first_present(raw, juice_fields) if juice_fields else None
    juice_label = ""
    if juice_value is not None:
        try:
            j_int = int(round(float(juice_value)))
            # Sanity check: allow NHL puckline / runline juice up to ±600
            if spec["key"] in ("spread", "total") and (j_int > 600 or j_int < -600):
                juice_label = ""
                juice_value = None
            else:
                juice_label = f"({j_int:+d})"
        except (ValueError, TypeError):
            juice_label = f"({juice_value})"

    sport_upper = str(raw.get("sport") or "").upper()
    if juice_label and raw_line_label != "-" and spec["key"] != "moneyline":
        display_line_label = f"{raw_line_label} {juice_label}"
        if sport_upper.startswith("NHL") and spec["key"] == "spread" and line_value is not None:
            away_pl_juice = raw.get("juice_spread_mgm")
            if away_pl_juice is not None:
                try:
                    aj_int = int(round(float(away_pl_juice)))
                    if -600 <= aj_int <= 600 and (juice_value is None or aj_int != int(round(float(juice_value)))):
                        opp_line = _format_line(-float(line_value), market_key="spread")
                        display_line_label = f"{raw_line_label} {juice_label} / {opp_line} ({aj_int:+d})"
                except (ValueError, TypeError):
                    pass
        elif sport_upper.startswith("NHL") and spec["key"] == "total":
            under_juice = raw.get("juice_total_mgm")
            if under_juice is not None and juice_value is not None:
                try:
                    oj_int = int(round(float(juice_value)))
                    uj_int = int(round(float(under_juice)))
                    if -600 <= uj_int <= 600:
                        display_line_label = f"{raw_line_label} (O {oj_int:+d} / U {uj_int:+d})"
                except (ValueError, TypeError):
                    pass
    else:
        display_line_label = raw_line_label

    # Live odds tracking
    live_line_field = spec.get("live_line_field")
    live_juice_field = spec.get("live_juice_field")
    raw_live_line = raw.get(live_line_field) if live_line_field else None
    raw_live_juice = raw.get(live_juice_field) if live_juice_field else None
    live_odds_book = raw.get("live_odds_book") or ""

    has_live_odds = False
    live_line_label = ""
    is_game_final = bool(raw.get("is_final"))
    if not is_game_final and (raw_live_line is not None or (spec["key"] == "moneyline" and raw.get("live_moneyline") is not None)):
        has_live_odds = True
        if spec["key"] == "moneyline":
            live_val = raw.get("live_moneyline")
            live_line_label = _format_line(live_val, market_key="moneyline")
        else:
            live_str = _format_line(raw_live_line, market_key=spec["key"])
            if raw_live_juice is not None:
                try:
                    lj_int = int(round(float(raw_live_juice)))
                    live_line_label = f"{live_str} ({lj_int:+d})"
                except (ValueError, TypeError):
                    live_line_label = f"{live_str} ({raw_live_juice})"
            else:
                live_line_label = live_str

    # Compute Retail Public Ticket Average (EXCLUDING Circa & Syndicate 2), Corner LM/RLM Box,
    # and True 0-50-100% Scale geometry + Top-to-Bottom effective signal ranking.
    is_tot_mkt = (market_key == "total")
    left_side_short = "Under" if is_tot_mkt else (_lm_side_name(raw, market_key, -1.0) or "Road")
    right_side_short = "Over" if is_tot_mkt else (_lm_side_name(raw, market_key, 1.0) or "Home")

    retail_right_vals = []
    for s in sources:
        st, sc = s.get("tickets"), s.get("cash")
        r_tix = (float(st) if is_tot_mkt else (100.0 - float(st))) if st is not None else None
        r_cash = (float(sc) if is_tot_mkt else (100.0 - float(sc))) if sc is not None else None
        s["right_tix"] = r_tix
        s["right_cash"] = r_cash
        if s.get("key") not in ("circa", "jc") and r_tix is not None:
            retail_right_vals.append(r_tix)

    retail_avg_label = ""
    retail_pub_pct = None
    retail_pub_side = None  # 'left' (Road/Under) or 'right' (Home/Over)
    if retail_right_vals:
        r_avg = sum(retail_right_vals) / len(retail_right_vals)
        if r_avg >= 50.0:
            retail_pub_pct = int(round(r_avg))
            retail_pub_side = "right"
            retail_avg_label = f"Retail Avg: {retail_pub_pct}% {right_side_short} Tix"
        else:
            retail_pub_pct = int(round(100.0 - r_avg))
            retail_pub_side = "left"
            retail_avg_label = f"Retail Avg: {retail_pub_pct}% {left_side_short} Tix"

    lm_dir = None
    is_public_rlm = False
    lm_box_label = ""
    lm_box_style = ""
    lm_box_tooltip = lm_tooltip

    if lm_pct is not None:
        abs_lm = abs(lm_pct)
        if abs_lm < 0.5:
            lm_box_label = f"LM {lm_pct:+.1f}%"
            lm_box_style = (
                "background:rgba(148,163,184,0.12);"
                "color:#94a3b8;"
                "border:1px solid rgba(148,163,184,0.24);"
            )
        else:
            lm_dir = "left" if lm_pct < 0 else "right"
            lm_target = left_side_short if lm_dir == "left" else right_side_short
            arrow_glyph = "◀" if lm_dir == "left" else "▶"
            if abs_lm >= 1.8 and retail_pub_pct is not None and retail_pub_pct >= 60 and retail_pub_side and lm_dir != retail_pub_side:
                is_public_rlm = True

            tag_kind = "RLM" if is_public_rlm else "LM"
            lm_box_label = f"{tag_kind} {lm_pct:+.1f}% {arrow_glyph} {lm_target}"

            mag_norm = min(1.0, abs_lm / 14.0)
            if is_public_rlm:
                pub_boost = min(1.0, max(0.0, ((retail_pub_pct or 60) - 58.0) / 22.0))
                strength = min(1.0, 0.34 + 0.38 * mag_norm + 0.46 * pub_boost)
                faded_side_name = right_side_short if retail_pub_side == "right" else left_side_short
                lm_box_tooltip = (
                    f"True RLM: Line moved {lm_pct:+.1f}% toward {lm_target} "
                    f"AWAY from {retail_pub_pct}% (≥60%) Retail Avg {faded_side_name} tickets (excl. Circa)"
                )
            else:
                strength = min(0.54, 0.12 + 0.36 * mag_norm)
                if retail_avg_label:
                    lm_box_tooltip = f"Line moved {lm_pct:+.1f}% toward {lm_target} ({retail_avg_label})"

            bg_alpha = round(0.11 + 0.39 * strength, 2)
            bdr_alpha = round(0.28 + 0.64 * strength, 2)
            if lm_dir == "left":  # Green = Road / Under
                txt_col = "#ecfdf5" if strength >= 0.72 else ("#6ee7b7" if strength >= 0.4 else "#a7f3d0")
                glow = f"box-shadow:0 0 {int(5 + 10 * strength)}px rgba(16,185,129,{round(0.18 + 0.38 * strength, 2)});" if (is_public_rlm and strength >= 0.52) else ""
                lm_box_style = (
                    f"background:rgba(16,185,129,{bg_alpha});"
                    f"color:{txt_col};"
                    f"border:1px solid rgba(16,185,129,{bdr_alpha});"
                    f"{glow}"
                )
            else:  # Orange = Home / Over
                txt_col = "#fef3c7" if strength >= 0.72 else ("#fbbf24" if strength >= 0.4 else "#fde68a")
                glow = f"box-shadow:0 0 {int(5 + 10 * strength)}px rgba(245,158,11,{round(0.18 + 0.38 * strength, 2)});" if (is_public_rlm and strength >= 0.52) else ""
                lm_box_style = (
                    f"background:rgba(245,158,11,{bg_alpha});"
                    f"color:{txt_col};"
                    f"border:1px solid rgba(245,158,11,{bdr_alpha});"
                    f"{glow}"
                )

    # Enrich each source with True 0-50-100% Scale geometry, RLM chevrons, 80->50 vs 100->70 tiers, and sort Top -> Bottom
    short_bar_names = {"pp": "PP", "jc": "Syn 2"}
    picks_field_map = {"spread": ("picks_covers", "top10_picks_covers"), "moneyline": ("picks_covers_ml", "top10_picks_covers_ml"), "total": ("picks_covers_t", "top10_picks_covers_t")}
    for idx_s, s in enumerate(sources):
        s_key = s.get("key") or ""
        s_lbl = s.get("label") or ""
        s["bar_label"] = short_bar_names.get(s_key, s_lbl)
        if s_key == "covers":
            p_col, tp_col = picks_field_map.get(market_key, ("picks_covers", "top10_picks_covers"))
            p_raw = raw.get(p_col)
            tp_raw = raw.get(tp_col)
            picks_parts = []
            if p_raw:
                picks_parts.append(f"{int(p_raw):,} reg")
            if tp_raw:
                picks_parts.append(f"{int(tp_raw):,} Top10")
            picks_joined = " / ".join(picks_parts)
            picks_sfx = f", {picks_joined} picks" if picks_joined else ""
            pct_side = "Over" if is_tot_mkt else left_side_short
            g_num = s.get("gap")
            gap_dir_lbl = (
                f"{s.get('gap_label')} {right_side_short if float(g_num) > 0 else left_side_short}"
                if g_num not in (None, 0, 0.0)
                else str(s.get("gap_label") or "-")
            )
            s["table_label"] = "Covers (Reg vs Top 10%)"
            s["picks_note"] = f"{picks_joined} picks" if picks_joined else ""
            s["hover_title"] = (
                f"{s_lbl} (Top 10% − Regular): {s.get('tickets_label')} Reg / "
                f"{s.get('cash_label')} Top 10% on {pct_side} (Gap {gap_dir_lbl}{picks_sfx})"
            )
        else:
            s["table_label"] = s_lbl
            s["picks_note"] = ""
            s["hover_title"] = f"{s_lbl}: {s.get('tickets_label')} tix / {s.get('cash_label')} cash (Gap {s.get('gap_label')})"

        r_tix = s.get("right_tix")
        r_cash = s.get("right_cash")
        gap_val = s.get("gap")
        if r_tix is None or r_cash is None or gap_val is None:
            s["has_scale_pair"] = False
            s["eff_score"] = -1.0 - idx_s * 0.01
            unit_sfx = "Reg" if s_key == "covers" else "tix"
            if r_tix is not None:
                if r_tix >= 50.0:
                    s["tix_only_label"] = f"{int(round(r_tix))}% {right_side_short} {unit_sfx}"
                else:
                    s["tix_only_label"] = f"{int(round(100.0 - r_tix))}% {left_side_short} {unit_sfx}"
            else:
                s["tix_only_label"] = ""
            continue

        s["has_scale_pair"] = True
        x1 = round(min(r_tix, r_cash), 1)
        x2 = round(max(r_tix, r_cash), 1)
        span = round(x2 - x1, 1)
        abs_gap = abs(float(gap_val))
        is_zero_gap = (abs_gap < 0.5)
        go_left = (r_tix < 50.0) if is_zero_gap else (float(gap_val) < 0)  # Green = Road / Under

        pub_tix = int(round(r_tix if go_left else (100.0 - r_tix)))
        faded_cash = int(round(r_cash if go_left else (100.0 - r_cash)))
        sharp_cash = 100 - faded_cash
        rlm_confirms = bool(
            (not is_zero_gap)
            and is_public_rlm
            and abs_gap >= 3
            and ((go_left and lm_dir == "left") or ((not go_left) and float(gap_val) > 0 and lm_dir == "right"))
        )

        is_trap = (not is_zero_gap) and (faded_cash >= 62) and not (rlm_confirms and sharp_cash >= 68)
        is_whale_rlm = rlm_confirms and sharp_cash >= 68
        is_prime = (not is_zero_gap) and (pub_tix >= 70) and (faded_cash <= 56)
        show_rlm_arrows = False

        if is_trap:
            damp = 0.42
        elif is_whale_rlm:
            damp = 1.22
        elif is_prime:
            damp = 1.15
        else:
            damp = 0.90

        eff_score = abs_gap * damp + (1.0 if s_key == "circa" and abs_gap > 0 else 0.0) + (3.0 if (rlm_confirms and not is_trap) else 0.0) - idx_s * 0.001
        is_even_center = (span <= 1.5 and abs(r_cash - 50.0) <= 2.5)
        is_small_span = (span < 16.0)

        if is_even_center:
            scale_tip = "50%"
        elif span <= 1.5:
            scale_tip = f"{pub_tix}→{faded_cash}%"
        elif sharp_cash >= 68:
            sharp_tix = 100 - pub_tix
            scale_tip = f"{sharp_tix}→{sharp_cash}%"
        else:
            scale_tip = f"{'★ ' if is_prime else ''}{pub_tix}→{faded_cash}%"

        bar_classes = []
        bar_inline_style = f"left:{x1}%;width:{max(2.0, span)}%;"
        inside_text_class = "scale-bar-name-light" if go_left else "scale-bar-name-dark"
        tip_color = "#34d399" if go_left else "#fbbf24"

        if is_zero_gap:
            bar_classes.append("scale-bar-rounded")
            bar_inline_style += "background:rgba(148,163,184,0.55);"
            inside_text_class = "scale-bar-name-light"
            tip_color = "#cbd5e1"
        elif is_whale_rlm or is_prime or rlm_confirms:
            bar_classes.append("scale-bar-rounded")
            if go_left:
                bar_inline_style += "background:linear-gradient(90deg,#059669,#10b981);box-shadow:0 0 8px rgba(16,185,129,0.28);"
            else:
                bar_inline_style += "background:linear-gradient(90deg,#ea580c,#f59e0b);box-shadow:0 0 8px rgba(245,158,11,0.28);"
        else:
            bar_classes.append("scale-bar-rounded")
            if go_left:
                bar_inline_style += "background:rgba(16,185,129,0.78);"
                tip_color = "#6ee7b7"
            else:
                bar_inline_style += "background:rgba(245,158,11,0.82);"
                tip_color = "#fcd34d"

        # Smart anti-clipping label anchor for 0-50-100% Snapshot view (used on Analysis Page)
        min_edge_space = 34.0 if is_small_span else 22.0
        if go_left:
            if x1 >= min_edge_space:
                label_on_left = True
                label_pos_style = f"right:{round(100.0 - x1 + 1.2, 1)}%;"
            else:
                label_on_left = False
                label_pos_style = f"left:{round(x2 + 1.2, 1)}%;"
        else:
            if x2 <= (100.0 - min_edge_space):
                label_on_left = False
                label_pos_style = f"left:{round(x2 + 1.2, 1)}%;"
            else:
                label_on_left = True
                label_pos_style = f"right:{round(100.0 - x1 + 1.2, 1)}%;"

        # Cascading Pressure from 50% Centerline geometry (used on main Board cards)
        # Shoots LEFT from 50% in Green when favoring Road/Under (go_left), or RIGHT from 50% in Amber when favoring Home/Over.
        cas_width = round(min(48.5, max(2.5, abs_gap * 0.92)), 1)
        if is_zero_gap:
            cas_left = 48.8
            cas_width = 2.4
            cas_bg = "background:rgba(148,163,184,0.55);"
        elif go_left:
            cas_left = round(50.0 - cas_width, 1)
            cas_bg = (
                "background:linear-gradient(90deg,#059669,#10b981);box-shadow:0 0 7px rgba(16,185,129,0.25);"
                if (is_whale_rlm or is_prime or rlm_confirms)
                else "background:rgba(16,185,129,0.82);"
            )
        else:
            cas_left = 50.0
            cas_bg = (
                "background:linear-gradient(90deg,#d97706,#f59e0b);box-shadow:0 0 7px rgba(245,158,11,0.25);"
                if (is_whale_rlm or is_prime or rlm_confirms)
                else "background:rgba(245,158,11,0.84);"
            )

        cas_bar_style = f"left:{cas_left}%;width:{cas_width}%;{cas_bg}"
        fav_tix = int(round((100.0 - r_tix) if go_left else r_tix))
        fav_cash = int(round((100.0 - r_cash) if go_left else r_cash))
        gap_int = int(round(float(gap_val)))
        cas_pct_str = f"{fav_tix}/{fav_cash}% ({gap_int:+d}%)"
        cas_short_pct = f"{fav_tix}/{fav_cash}% {gap_int:+d}%"
        cas_full_str = f"{s['bar_label']} {cas_short_pct}"

        # Placement rules for white text on Cascading 50% bar:
        # - 'full_inside': bar is wide enough (>= 33% of card width) to hold "Book tix/cash% gap%" inside in white text
        # - 'name_inside': bar is medium width (16%..33%) -> white Book name inside bar, "%s" right outside the bar
        # - 'split_sides': bar is narrow (< 16%) -> white Book name on one side of 50%/bar, "%s" on the other side
        if cas_width >= 33.0:
            cas_mode = "full_inside"
            cas_outside_style = ""
            cas_opp_style = ""
        elif cas_width >= 16.0:
            cas_mode = "name_inside"
            if go_left:
                # Bar is in [50-cas_width, 50]; place %s to the right of 50% if left edge < 22%, else to left of bar
                if cas_left >= 22.0:
                    cas_outside_style = f"right:{round(50.0 + cas_width + 1.2, 1)}%;"
                else:
                    cas_outside_style = "left:51.5%;"
            else:
                # Bar is in [50, 50+cas_width]; place %s to the right of bar if right edge <= 78%, else to left of 50%
                if (50.0 + cas_width) <= 78.0:
                    cas_outside_style = f"left:{round(50.0 + cas_width + 1.2, 1)}%;"
                else:
                    cas_outside_style = "right:51.5%;"
            cas_opp_style = ""
        else:
            cas_mode = "split_sides"
            if go_left:
                # Bar shoots slightly left from 50%: put Book name on the left of the bar and %s to the right of 50%
                cas_outside_style = f"right:{round(50.0 + cas_width + 1.4, 1)}%;"
                cas_opp_style = "left:51.5%;"
            else:
                # Bar shoots slightly right from 50%: put Book name to the left of 50% and %s to the right of the bar
                cas_outside_style = "right:51.5%;"
                cas_opp_style = f"left:{round(50.0 + cas_width + 1.4, 1)}%;"

        s.update(
            {
                "x1": x1,
                "x2": x2,
                "span": span,
                "go_left": go_left,
                "is_even_center": is_even_center,
                "is_small_span": is_small_span,
                "is_trap": False,
                "is_prime": is_prime,
                "is_whale_rlm": is_whale_rlm,
                "show_rlm_arrows": show_rlm_arrows,
                "scale_tip": scale_tip,
                "tip_color": tip_color,
                "bar_classes": " ".join(bar_classes),
                "bar_inline_style": bar_inline_style,
                "inside_text_class": "scale-bar-name-light",
                "label_on_left": label_on_left,
                "label_pos_style": label_pos_style,
                "eff_score": abs_gap + (0.5 if s_key == "circa" and abs_gap > 0 else 0.0) - idx_s * 0.001,
                "cas_bar_style": cas_bar_style,
                "cas_mode": cas_mode,
                "cas_full_str": cas_full_str,
                "cas_pct_str": cas_pct_str,
                "cas_short_pct": cas_short_pct,
                "cas_outside_style": cas_outside_style,
                "cas_opp_style": cas_opp_style,
            }
        )

    # Sort cascading bars from largest pressure at the top to smallest at the bottom
    sources.sort(key=lambda item: item.get("eff_score", -99.0), reverse=True)

    pattern_info = _build_market_pattern_info(
        raw=raw,
        market_key=spec["key"],
        sources=sources,
        combined_gap=combined_gap,
        avg_gap=avg_gap,
        lm_pct=lm_pct,
        is_public_rlm=is_public_rlm,
        retail_pub_pct=retail_pub_pct,
        retail_pub_side=retail_pub_side,
        left_side_short=left_side_short,
        right_side_short=right_side_short,
        line_value=line_value,
        display_line_label=display_line_label,
        sharp_pick=sharp_pick,
    )

    return {
        "key": spec["key"],
        "label": spec["label"],
        "sources": sources,
        "source_count": len(sources),
        "combined_gap": combined_gap,
        "combined_gap_label": _format_gap(combined_gap),
        "avg_gap": avg_gap,
        "avg_gap_label": _format_gap(avg_gap),
        "level": signal_level(combined_gap),
        "pressure_label": pressure_label(
            combined_gap,
            cash_minus_tickets=spec.get("cash_minus_tickets", False),
        ),
        "sharp_pick": sharp_pick,
        "sharp_pick_label": sharp_pick_label(sharp_pick, raw),
        "sharp_reason": sharp_reason(spec["key"], combined_gap),
        "pattern_key": pattern_info.get("key", ""),
        "pattern_title": pattern_info.get("title", ""),
        "pattern_side": pattern_info.get("side"),
        "pattern_note": pattern_info.get("note", ""),
        "show_pattern_note": False,
        "line": line_value,
        "raw_line_label": raw_line_label,
        "line_label": display_line_label,
        "juice": juice_value,
        "juice_label": juice_label,
        "has_live_odds": has_live_odds,
        "live_line_label": live_line_label,
        "live_odds_book": live_odds_book,
        "winning_side": winning_side,
        "lm_pct": lm_pct,
        "lm_label": lm_label,
        "is_lm_highlight": is_lm_highlight,
        "is_lm_big": is_lm_big,
        "lm_big_note": lm_big_note,
        "lm_tooltip": lm_tooltip,
        "retail_avg_label": retail_avg_label,
        "retail_pub_pct": retail_pub_pct,
        "is_public_rlm": is_public_rlm,
        "lm_box_label": lm_box_label,
        "lm_box_style": lm_box_style,
        "lm_box_tooltip": lm_box_tooltip,
        "prediction": "",
        "consensus_label": "No picks",
        "pick_options": [],
    }


def grade_market_outcome(raw, market_key, line_val, pick=None):
    is_final = bool(raw.get("is_final")) or str(raw.get("status") or "").lower() in ("final", "finished", "completed")
    if not is_final:
        return None

    sport_str = (raw.get("sport") or raw.get("sport_prefix") or "").upper()
    is_tennis = sport_str in ("TEN", "TENNIS") or sport_str.startswith("TEN")
    is_soccer = (
        sport_str.startswith("SOC")
        or sport_str in ("WORLD-CUP", "WORLDCUP", "SOCCER", "MLS", "WSOC")
    )

    away_score = raw.get("away_score")
    home_score = raw.get("home_score")
    away_reg = raw.get("away_reg_score")
    home_reg = raw.get("home_reg_score")

    if is_tennis and market_key == "moneyline":
        if (away_reg is None or home_reg is None) and (away_score is None or home_score is None):
            return None
    elif away_score is None or home_score is None:
        return None

    try:
        away_score = float(away_score) if away_score is not None else None
        home_score = float(home_score) if home_score is not None else None
    except (ValueError, TypeError):
        return None

    if market_key == "moneyline":
        cover_ml = raw.get("cover_ml")
        if cover_ml is not None:
            if isinstance(cover_ml, str) and cover_ml.lower() in ("home", "away", "push", "draw"):
                res_ml = cover_ml.lower()
                return "draw" if (is_soccer and res_ml == "push") else res_ml
            try:
                f_cover_ml = float(cover_ml)
                if f_cover_ml > 0:
                    return "home"
                elif f_cover_ml < 0:
                    return "away"
                elif f_cover_ml == 0:
                    return "draw" if is_soccer else "push"
            except (ValueError, TypeError):
                pass
        # In Tennis, Moneyline winner is based on Sets Won (home_reg_score vs away_reg_score)
        if is_tennis:
            if home_reg is not None and away_reg is not None and (home_reg > 0 or away_reg > 0):
                if home_reg > away_reg:
                    return "home"
                elif away_reg > home_reg:
                    return "away"
                else:
                    return "push"
        if home_score is not None and away_score is not None:
            if home_score > away_score:
                return "home"
            elif away_score > home_score:
                return "away"
            else:
                return "draw" if is_soccer else "push"
        return None

    elif market_key == "total":
        cover_t = raw.get("cover_t")
        if cover_t is not None:
            if isinstance(cover_t, str) and cover_t.lower() in ("over", "under", "push"):
                return cover_t.lower()
            try:
                f_cover_t = float(cover_t)
                if f_cover_t > 0:
                    return "over"
                elif f_cover_t < 0:
                    return "under"
                elif f_cover_t == 0:
                    return "push"
            except (ValueError, TypeError):
                pass
        if away_score is None or home_score is None:
            return None
        total_pts = away_score + home_score
        try:
            line_total = float(line_val) if line_val is not None else None
        except (ValueError, TypeError):
            line_total = None
        if line_total is not None:
            if abs(total_pts - line_total) < 0.001:
                return "push"
            elif total_pts > line_total:
                return "over"
            elif total_pts < line_total:
                return "under"
        return None

    elif market_key == "spread":
        cover = raw.get("cover")
        if cover is not None:
            if isinstance(cover, str) and cover.lower() in ("home", "away", "push"):
                return cover.lower()
            try:
                f_cover = float(cover)
                if f_cover > 0:
                    return "home"
                elif f_cover < 0:
                    return "away"
                elif f_cover == 0:
                    return "push"
            except (ValueError, TypeError):
                pass

        if away_score is None or home_score is None:
            return None

        sport_up = (raw.get("sport") or "").upper()
        if sport_up in ("UFC", "MMA"):
            cover_ml = raw.get("cover_ml")
            if cover_ml is not None:
                if cover_ml > 0:
                    return "home"
                elif cover_ml < 0:
                    return "away"
                elif cover_ml == 0:
                    return "push"
            if home_score > away_score:
                return "home"
            elif away_score > home_score:
                return "away"
            else:
                return "push"

        try:
            spread_line = float(line_val) if line_val is not None else 0.0
        except (ValueError, TypeError):
            spread_line = 0.0

        diff = (home_score + spread_line) - away_score
        if abs(diff) < 0.001:
            return "push"
        elif diff > 0:
            return "home"
        else:
            return "away"

    elif market_key in ("team_total", "tt"):
        if away_score is None or home_score is None:
            return None

        # Resolve line_val from selection_text if missing
        if line_val is None:
            sel_text = raw.get("selection_text") or raw.get("clean_pick_text") or raw.get("pick_text") or ""
            m = re.search(r'(?:over|under)\s+([\d.]+)', str(sel_text), re.I)
            if m:
                try:
                    line_val = float(m.group(1))
                except (ValueError, TypeError):
                    pass
        if line_val is None:
            return None

        try:
            f_line = float(line_val)
        except (ValueError, TypeError):
            return None

        pick_clean = str(pick or raw.get("pick") or "").lower().strip()
        if "away" in pick_clean:
            target_score = away_score
            side_prefix = "away"
        elif "home" in pick_clean:
            target_score = home_score
            side_prefix = "home"
        else:
            return None

        diff = target_score - f_line
        if abs(diff) < 0.001:
            return "push"
        elif diff > 0:
            return f"{side_prefix}_over"
        else:
            return f"{side_prefix}_under"

    return None


def extract_game_result_score(raw, market_key):
    """
    Extracts short score string for WIN/LOSS bubbles:
    - Tennis:
        - moneyline -> sets score: f"{away_reg}-{home_reg}"
        - spread -> games score: f"{away_score}-{home_score}"
        - total -> total games: f"Total: {tot}"
    - Other sports:
        - total -> f"Total: {tot}"
        - spread/moneyline -> f"{away_score}-{home_score}"
    """
    if not raw:
        return None

    sport_str = (raw.get("sport") or raw.get("sport_prefix") or "").upper()
    is_tennis = sport_str in ("TEN", "TENNIS") or sport_str.startswith("TEN")

    away_score = raw.get("away_score")
    home_score = raw.get("home_score")
    away_reg = raw.get("away_reg_score")
    home_reg = raw.get("home_reg_score")

    if is_tennis:
        if market_key == "moneyline":
            if away_reg is not None and home_reg is not None:
                try:
                    return f"{int(away_reg)}-{int(home_reg)}"
                except (ValueError, TypeError):
                    pass
        elif market_key == "total":
            if away_score is not None and home_score is not None:
                try:
                    tot = float(away_score) + float(home_score)
                    tot_str = f"{int(tot)}" if tot % 1 == 0 else f"{tot:g}"
                    return f"Total: {tot_str}"
                except (ValueError, TypeError):
                    pass
        else:  # spread
            if away_score is not None and home_score is not None:
                try:
                    a_sc = int(round(float(away_score))) if float(away_score) % 1 == 0 else round(float(away_score), 1)
                    h_sc = int(round(float(home_score))) if float(home_score) % 1 == 0 else round(float(home_score), 1)
                    return f"{a_sc}-{h_sc}"
                except (ValueError, TypeError):
                    pass

    # Non-tennis sports (or fallback if tennis scores weren't matched above)
    if away_score is None or home_score is None:
        if is_tennis and away_reg is not None and home_reg is not None:
            try:
                return f"{int(away_reg)}-{int(home_reg)}"
            except (ValueError, TypeError):
                pass
        return None

    try:
        f_a = float(away_score)
        f_h = float(home_score)
    except (ValueError, TypeError):
        return None

    if market_key == "total":
        tot = f_a + f_h
        tot_str = f"{int(tot)}" if tot % 1 == 0 else f"{tot:g}"
        return f"Total: {tot_str}"
    else:
        a_sc = int(round(f_a)) if f_a % 1 == 0 else round(f_a, 1)
        h_sc = int(round(f_h)) if f_h % 1 == 0 else round(f_h, 1)
        return f"{a_sc}-{h_sc}"


def check_live_covering(raw, market_key, pick, line_val=None):
    """
    For in-progress / unfinalized games that have scores, checks whether the
    pick is currently covering the spread/moneyline, or if it is neutral (total / tie).
    Returns:
        "covering" -> green
        "failing"  -> red
        "neutral"  -> neutral color
        None       -> no score data yet
    """
    if not raw or not market_key or not pick:
        return None

    sport_str = (raw.get("sport") or raw.get("sport_prefix") or "").upper()
    is_tennis = sport_str in ("TEN", "TENNIS") or sport_str.startswith("TEN")

    away_score = raw.get("away_score")
    home_score = raw.get("home_score")
    away_reg = raw.get("away_reg_score")
    home_reg = raw.get("home_reg_score")

    has_scores = (away_score is not None and home_score is not None) or (is_tennis and away_reg is not None and home_reg is not None)
    if not has_scores:
        return None

    pick_clean = str(pick).lower().strip()

    if market_key == "total":
        return "neutral"

    if market_key == "moneyline":
        if is_tennis:
            if away_reg is not None and home_reg is not None and (away_reg > 0 or home_reg > 0):
                if pick_clean == "away":
                    return "covering" if away_reg > home_reg else ("failing" if home_reg > away_reg else "neutral")
                elif pick_clean == "home":
                    return "covering" if home_reg > away_reg else ("failing" if away_reg > home_reg else "neutral")
            if away_score is not None and home_score is not None:
                try:
                    f_a = float(away_score)
                    f_h = float(home_score)
                    if f_a == f_h:
                        return "neutral"
                    if pick_clean == "away":
                        return "covering" if f_a > f_h else "failing"
                    elif pick_clean == "home":
                        return "covering" if f_h > f_a else "failing"
                except (ValueError, TypeError):
                    pass
            return "neutral"

        if away_score is not None and home_score is not None:
            try:
                f_a = float(away_score)
                f_h = float(home_score)
                if f_a == f_h:
                    return "neutral"
                if pick_clean == "away":
                    return "covering" if f_a > f_h else "failing"
                elif pick_clean == "home":
                    return "covering" if f_h > f_a else "failing"
            except (ValueError, TypeError):
                pass
        return "neutral"

    if market_key == "spread":
        if away_score is not None and home_score is not None:
            try:
                f_a = float(away_score)
                f_h = float(home_score)
                sp_val = float(line_val) if line_val is not None else 0.0
                diff = (f_h + sp_val) - f_a
                if abs(diff) < 0.001:
                    return "neutral"
                if pick_clean == "home":
                    return "covering" if diff > 0 else "failing"
                elif pick_clean == "away":
                    return "covering" if diff < 0 else "failing"
            except (ValueError, TypeError):
                pass
        return "neutral"

    if market_key in ("team_total", "tt"):
        if away_score is None or home_score is None:
            return "neutral"
        try:
            f_a = float(away_score)
            f_h = float(home_score)
            if "away" in pick_clean:
                cur_sc = f_a
            elif "home" in pick_clean:
                cur_sc = f_h
            else:
                return "neutral"

            if line_val is None:
                sel_text = raw.get("selection_text") or raw.get("clean_pick_text") or raw.get("pick_text") or ""
                m = re.search(r'(?:over|under)\s+([\d.]+)', str(sel_text), re.I)
                if m:
                    line_val = float(m.group(1))

            if line_val is not None:
                f_line = float(line_val)
                if "under" in pick_clean:
                    return "failing" if cur_sc > f_line else "covering"
                elif "over" in pick_clean:
                    return "covering" if cur_sc > f_line else "neutral"
        except (ValueError, TypeError):
            pass
        return "neutral"

    return "neutral"


def compute_game_outcome(raw, market_key, pick, line_val=None):
    """
    Computes final score display, short score, winning side, and consensus prediction
    WIN/LOSS/PUSH result for a game pick.
    """
    if not raw:
        return None

    is_final = bool(raw.get("is_final")) or str(raw.get("status") or "").lower() in ("final", "finished", "completed")
    sport_str = (raw.get("sport") or raw.get("sport_prefix") or "").upper()
    is_tennis = sport_str in ("TEN", "TENNIS") or sport_str.startswith("TEN")

    away_team = raw.get("away_team") or "Away"
    home_team = raw.get("home_team") or "Home"
    away_score = raw.get("away_score")
    home_score = raw.get("home_score")
    away_reg = raw.get("away_reg_score")
    home_reg = raw.get("home_reg_score")

    has_scores = (away_score is not None and home_score is not None) or (is_tennis and away_reg is not None and home_reg is not None)
    if not is_final and not has_scores:
        return None

    # Resolve line_val if not provided
    if line_val is None:
        if market_key in ("team_total", "tt"):
            sel_text = raw.get("selection_text") or raw.get("clean_pick_text") or raw.get("pick_text") or ""
            m = re.search(r'(?:over|under)\s+([\d.]+)', str(sel_text), re.I)
            if m:
                try:
                    line_val = float(m.group(1))
                except (ValueError, TypeError):
                    pass
        else:
            spec = next((sp for sp in MARKET_SPECS if sp["key"] == market_key), None)
            if spec:
                line_val = first_present(raw, spec["line_fields"], market_key)

    # Score display
    score_display = ""
    short_score = extract_game_result_score(raw, market_key)

    if is_tennis:
        if market_key == "moneyline" and away_reg is not None and home_reg is not None:
            try:
                score_display = f"{away_team} {int(away_reg)}, {home_team} {int(home_reg)} (Sets: {int(away_reg)}-{int(home_reg)})"
            except (ValueError, TypeError):
                pass
        elif market_key == "total" and away_score is not None and home_score is not None:
            try:
                tot = float(away_score) + float(home_score)
                tot_str = f"{int(tot)}" if tot % 1 == 0 else f"{tot:g}"
                score_display = f"{away_team} {int(round(float(away_score)))}, {home_team} {int(round(float(home_score)))} (Total Games: {tot_str})"
            except (ValueError, TypeError):
                pass
        elif away_score is not None and home_score is not None:
            try:
                a_sc = int(round(float(away_score))) if float(away_score) % 1 == 0 else round(float(away_score), 1)
                h_sc = int(round(float(home_score))) if float(home_score) % 1 == 0 else round(float(home_score), 1)
                score_display = f"{away_team} {a_sc}, {home_team} {h_sc} (Games: {a_sc}-{h_sc})"
            except (ValueError, TypeError):
                pass
    else:
        if away_score is not None and home_score is not None:
            try:
                f_a = float(away_score)
                f_h = float(home_score)
                a_sc = int(round(f_a)) if f_a % 1 == 0 else round(f_a, 1)
                h_sc = int(round(f_h)) if f_h % 1 == 0 else round(f_h, 1)
                if market_key == "total":
                    tot = f_a + f_h
                    tot_str = f"{int(tot)}" if tot % 1 == 0 else f"{tot:g}"
                    score_display = f"{away_team} {a_sc}, {home_team} {h_sc} (Total: {tot_str})"
                else:
                    score_display = f"{away_team} {a_sc}, {home_team} {h_sc}"
            except (ValueError, TypeError):
                pass

    if not score_display:
        score_display = f"{away_team} @ {home_team}"

    # Grade winning side
    winning_side = grade_market_outcome(raw, market_key, line_val, pick=pick)
    result_label = "PENDING"
    result_class = "pending"

    if winning_side:
        if winning_side.lower() == "push":
            result_label = "PUSH"
            result_class = "push"
        elif pick and winning_side.lower() == str(pick).lower():
            result_label = "WIN"
            result_class = "win"
        else:
            result_label = "LOSS"
            result_class = "loss"
    elif not is_final and has_scores:
        # Check live covering status for in-progress games
        live_status = check_live_covering(raw, market_key, pick, line_val)
        if live_status == "covering":
            result_class = "pending-covering"
        elif live_status == "failing":
            result_class = "pending-failing"
        elif live_status == "neutral":
            result_class = "pending-neutral"

    return {
        "is_final": is_final,
        "score_display": score_display,
        "short_score": short_score,
        "winning_side": winning_side,
        "result_label": result_label,
        "result_class": result_class,
    }


def compute_gap(tickets, cash, cash_minus_tickets=False):
    if tickets is None or cash is None:
        return None
    gap = cash - tickets if cash_minus_tickets else tickets - cash
    return _clean_number(gap)


def normalize_percentage(value, invert=False):
    value = _to_number(value)
    if value is None or value < 0 or value > 100:
        return None
    return _clean_number(100 - value) if invert else value


def sharp_pick_for_market(market, gap):
    if gap is None or gap == 0:
        return ""
    if market == "total":
        return "under" if gap < 0 else "over"
    return "away" if gap < 0 else "home"


def sharp_pick_label(pick, row):
    if pick == "away":
        return row.get("away_team") or "Away"
    if pick == "home":
        return row.get("home_team") or "Home"
    return PICK_LABELS.get(pick, "")


def sharp_reason(market, gap):
    if gap is None or gap == 0:
        return "No directional lean"
    if market == "total":
        return "Negative favors Under" if gap < 0 else "Positive favors Over"
    return "Negative favors road" if gap < 0 else "Positive favors home"


def filter_rows_by_min_sources(rows, min_sources):
    try:
        min_src = int(min_sources)
    except (ValueError, TypeError):
        min_src = 1
    if min_src <= 1:
        return rows
    res = []
    for row in rows:
        sport = (row.get("sport") or row.get("sport_prefix") or "").upper()
        if sport == "NBA" and is_nba_preseason_game(_extract_game_date(row, row.get("raw"))):
            res.append(row)
        elif len(row.get("source_badges") or []) >= min_src:
            res.append(row)
    return res


def sort_board_rows(rows, sort_key):
    if sort_key in ("top_signals", "top_signal", "gap_desc"):
        sort_key = "individual_gap"
    elif sort_key in ("best_values", "best_value"):
        sort_key = "per_source"
    elif sort_key == "sharp_sides":
        sort_key = "spread"
    elif sort_key == "sharp_ml":
        sort_key = "moneyline"
    elif sort_key == "sharp_total":
        sort_key = "total"
    elif sort_key in ("team_total", "sharp_team_total"):
        sort_key = "total_combined"

    for row in rows:
        if "max_composite_score" not in row:
            attach_composite_scores([row])
        row["mobile_default_market"] = resolve_mobile_default_market(row, sort_key=sort_key)

    if sort_key == "ai_single":
        def ai_single_sort_value(row):
            scores = []
            if row.get("max_single_ai_score") is not None:
                scores.append(float(row["max_single_ai_score"]))
            for m in row.get("markets", []):
                if m.get("max_single_ai_score") is not None:
                    scores.append(float(m["max_single_ai_score"]))
                elif m.get("betsy_ai_score") is not None:
                    scores.append(float(m["betsy_ai_score"]))
                elif m.get("vsin_ai_score") is not None:
                    scores.append(float(m["vsin_ai_score"]))
            for p in row.get("vsin_picks", []):
                s = p.get("score")
                if s is not None and s != "-":
                    try:
                        scores.append(float(s))
                    except (ValueError, TypeError):
                        pass
            if not scores:
                return (True, 0.0, 0)
            return (False, -max(scores), -int(row.get("max_composite_score") or 0))

        return sorted(rows, key=ai_single_sort_value)

    if sort_key == "ai_top3":
        def ai_top3_sort_value(row):
            scores = []
            for m in row.get("markets", []):
                v = m.get("top3_ai_score") if m.get("top3_ai_score") is not None else m.get("betsy_ai_score")
                if v is not None:
                    try:
                        scores.append(float(v))
                    except (ValueError, TypeError):
                        pass
            if not scores:
                return (True, 0.0, 0)
            return (False, -max(scores), -int(row.get("max_composite_score") or 0))

        return sorted(rows, key=ai_top3_sort_value)

    if sort_key == "ai_fades":
        def ai_fades_sort_value(row):
            fade_scores = []
            all_low = []
            for m in row.get("markets", []):
                for k in ("min_fade_ai_score", "top3_ai_score", "betsy_ai_score", "vsin_ai_score"):
                    v = m.get(k)
                    if v is not None:
                        try:
                            fv = float(v)
                            if fv > 0:
                                all_low.append(fv)
                                if fv < 3.5:
                                    fade_scores.append(fv)
                        except (ValueError, TypeError):
                            pass
            for p in row.get("vsin_picks", []):
                s = p.get("score")
                if s is not None and s != "-":
                    try:
                        fv = float(s)
                        if fv > 0:
                            all_low.append(fv)
                            if fv < 3.5:
                                fade_scores.append(fv)
                    except (ValueError, TypeError):
                        pass
            if fade_scores:
                # Bucket 0: verified < 3.5 AI fade candidates, lowest score first (strongest fade!)
                return (0, min(fade_scores), -int(row.get("max_composite_score") or 0))
            if all_low:
                return (1, min(all_low), -int(row.get("max_composite_score") or 0))
            return (2, 99.0, 0)

        return sorted(rows, key=ai_fades_sort_value)

    if sort_key == "pre_ai_cs":
        def pre_ai_cs_sort_value(row):
            markets = row.get("markets") or []
            best_pre = max((int(m.get("pre_ai_composite_score") or 0) for m in markets), default=0)
            best_tot = max((int(m.get("composite_score") or 0) for m in markets), default=0)
            max_gap = max((abs(float(m.get("combined_gap") or 0.0)) for m in markets), default=0.0)
            if best_pre <= 0 and best_tot <= 0:
                return (True, 0, 0, 0.0)
            return (False, -best_pre, -best_tot, -max_gap)

        return sorted(rows, key=pre_ai_cs_sort_value)

    if sort_key == "post_ai_cs":
        def post_ai_cs_sort_value(row):
            markets = row.get("markets") or []
            ai_graded_cs = [
                int(m.get("composite_score") or 0)
                for m in markets
                if m.get("ai_box_has_score") or m.get("ai_score") is not None
            ]
            best_post_ai = max(ai_graded_cs) if ai_graded_cs else 0
            best_any_cs = max((int(m.get("composite_score") or 0) for m in markets), default=0)
            best_ai_raw = max((float(m.get("ai_score") or 0.0) for m in markets if m.get("ai_score") is not None), default=0.0)
            if best_any_cs <= 0:
                return (2, 0, 0.0, 0)
            if ai_graded_cs:
                return (0, -best_post_ai, -best_ai_raw, -best_any_cs)
            return (1, -best_any_cs, 0.0, 0)

        return sorted(rows, key=post_ai_cs_sort_value)

    if sort_key in ("stars_aligned", "composite", "composite_score"):
        def stars_aligned_sort_value(row):
            markets = row.get("markets") or []
            m_side = markets[0] if len(markets) > 0 else {}
            m_ml = markets[1] if len(markets) > 1 else {}
            m_tot = markets[2] if len(markets) > 2 else {}

            c_side = int(m_side.get("composite_score") or 0)
            c_ml = int(m_ml.get("composite_score") or 0)
            c_tot = int(m_tot.get("composite_score") or 0)
            max_single = max(c_side, c_ml, c_tot, int(row.get("max_composite_score") or 0))
            if max_single <= 0:
                return (True, 0, 0, 0, 0.0)

            g_side = float(m_side.get("combined_gap") or 0.0)
            g_ml = float(m_ml.get("combined_gap") or 0.0)
            g_tot = float(m_tot.get("combined_gap") or 0.0)

            # Combined Side + ML: reward aligned Side + ML composite scores; penalize opposing leans
            if g_side != 0.0 and g_ml != 0.0 and (g_side * g_ml < 0):
                side_plus_ml = abs(c_side - c_ml)
            else:
                side_plus_ml = c_side + c_ml

            # Combined Side + Total
            side_plus_total = c_side + c_tot
            max_gap = max(abs(g_side), abs(g_ml), abs(g_tot))
            return (False, -max_single, -side_plus_ml, -side_plus_total, -max_gap)

        return sorted(rows, key=stars_aligned_sort_value)

    if sort_key == "starting_soon":
        try:
            from zoneinfo import ZoneInfo
            now_est = datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
        except Exception:
            now_est = datetime.now()
        cutoff_recent = now_est - timedelta(minutes=10)

        def starting_soon_sort_value(row):
            raw_dt = row.get("raw_date") or row.get("date")
            if raw_dt is None:
                dt_obj = datetime.max
            elif isinstance(raw_dt, datetime):
                dt_obj = raw_dt.replace(tzinfo=None) if raw_dt.tzinfo else raw_dt
            elif isinstance(raw_dt, date):
                dt_obj = datetime.combine(raw_dt, datetime.min.time())
            else:
                dt_obj = datetime.max

            is_placeholder = (dt_obj == datetime.max or dt_obj.time() == datetime.min.time())
            if is_placeholder:
                bucket = 2
            elif dt_obj >= cutoff_recent:
                bucket = 0
            else:
                bucket = 1
            c_sc = int(row.get("max_composite_score") or 0)
            return (bucket, dt_obj, -c_sc, row.get("sport") or "", row.get("away_team") or "")

        return sorted(rows, key=starting_soon_sort_value)

    if sort_key in ("fdb", "sharpmush"):
        def fdb_sort_value(row):
            fdb_val = row.get("fdb_max_abs")
            if fdb_val is None:
                return (True, 0.0)
            return (False, -float(fdb_val))

        return sorted(rows, key=fdb_sort_value)

    if sort_key in ("health", "health_gap"):
        def health_sort_value(row):
            h_diff = row.get("abs_health_diff")
            if h_diff is None:
                return (True, 0.0)
            return (False, -float(h_diff))

        return sorted(rows, key=health_sort_value)

    if sort_key == "time":
        def time_sort_value(row):
            raw_dt = row.get("raw_date") or row.get("date")
            if raw_dt is None:
                dt_obj = datetime.max
            elif isinstance(raw_dt, datetime):
                dt_obj = raw_dt
            elif isinstance(raw_dt, date):
                dt_obj = datetime.combine(raw_dt, datetime.min.time())
            else:
                dt_obj = datetime.max

            is_missing = (dt_obj == datetime.max or dt_obj.time() == datetime.min.time())
            return (is_missing, dt_obj, row.get("sport") or "", row.get("away_team") or "")

        return sorted(rows, key=time_sort_value)

    if sort_key == "sides":
        def combined_side_sort_value(row):
            gaps = [row["markets"][index]["combined_gap"] for index in (0, 1)]
            populated = [gap for gap in gaps if gap is not None]
            combined_gap = sum(populated) if populated else 0
            return (not populated, -abs(float(combined_gap)))

        return sorted(rows, key=combined_side_sort_value)

    if sort_key == "cash_majority":
        def cash_majority_sort_value(row):
            raw_diffs = []
            moneyline_market = row["markets"][1]
            for source in moneyline_market["sources"]:
                cash_val = source.get("cash")
                if cash_val is not None:
                    raw_diffs.append(float(cash_val) - 50.0)
            if not raw_diffs:
                return (True, 0.0)
            combined_diff_sum = sum(raw_diffs)
            return (False, -abs(combined_diff_sum))

        return sorted(rows, key=cash_majority_sort_value)

    if sort_key == "total_combined":
        def total_combined_sort_value(row):
            side_raw_gaps = [
                source["gap"]
                for market in row["markets"][:2]
                for source in market["sources"]
                if source.get("gap") is not None
            ]
            side_sum = sum(side_raw_gaps) if side_raw_gaps else None

            total_raw_gaps = [
                source["gap"]
                for source in row["markets"][2]["sources"]
                if source.get("gap") is not None
            ]
            total_sum = sum(total_raw_gaps) if total_raw_gaps else None

            if side_sum is None and total_sum is None:
                return (True, 0.0)

            total_combined_gap = abs(float(side_sum or 0.0)) + abs(float(total_sum or 0.0))
            return (False, -total_combined_gap)

        return sorted(rows, key=total_combined_sort_value)

    if sort_key in ("individual_gap", "individual_combined"):
        def individual_gap_sort_value(row):
            gaps = [
                abs(float(m["combined_gap"]))
                for m in row.get("markets", [])
                if m.get("combined_gap") is not None
            ]
            if not gaps:
                return (True, 0.0)
            return (False, -max(gaps))

        return sorted(rows, key=individual_gap_sort_value)

    if sort_key in ("per_source", "avg_gap"):
        for row in rows:
            for m in row.get("markets", []):
                bv_m = evaluate_best_value_market(row, m)
                if bv_m.get("qualifies") and bv_m.get("badge_text") and not m.get("combined_badge"):
                    m["combined_badge"] = bv_m["badge_text"]

        def best_values_sort_value(row):
            bv = evaluate_best_value_game(row)
            return (
                not bv.get("has_any_signal", False),
                -int(bv.get("tier", 0)),
                -float(bv.get("score", 0.0)),
                -float(bv.get("avg_gap", 0.0)),
            )

        return sorted(rows, key=best_values_sort_value)

    if sort_key == "vsin_count":
        def vsin_count_sort_value(row):
            counts = []
            for m in row.get("markets", []):
                cons = m.get("vsin_consensus")
                if cons and cons.get("agrees") and cons.get("count"):
                    try:
                        counts.append(int(cons["count"]))
                    except (ValueError, TypeError):
                        pass
            if not counts:
                if row.get("vsin_count"):
                    try:
                        counts.append(int(row["vsin_count"]))
                    except (ValueError, TypeError):
                        pass
            if not counts:
                return (True, 0)
            return (False, -max(counts))

        return sorted(rows, key=vsin_count_sort_value)

    if sort_key == "ai_score":
        def ai_score_sort_value(row):
            scores = []
            for p in row.get("vsin_picks", []):
                s = p.get("score")
                if s is not None and s != "-":
                    try:
                        scores.append(float(s))
                    except (ValueError, TypeError):
                        pass
            for m in row.get("markets", []):
                for k in ("betsy_ai_score", "vsin_ai_score"):
                    v = m.get(k)
                    if v is not None:
                        try:
                            scores.append(float(v))
                        except (ValueError, TypeError):
                            pass
            if not scores:
                return (True, 0.0)
            return (False, -max(scores))

        return sorted(rows, key=ai_score_sort_value)

    market_indexes = {"spread": 0, "moneyline": 1, "total": 2}
    market_index = market_indexes.get(sort_key)
    if market_index is None:
        return rows

    def sort_value(row):
        mkt = row["markets"][market_index]
        gap = mkt["combined_gap"]
        comp = int(mkt.get("composite_score") or 0)
        return (gap is None, -abs(float(gap or 0)), -comp)

    return sorted(rows, key=sort_value)


def is_ai_graded_game(row, thresh=0.0, model_type="moe"):
    try:
        min_thresh = float(thresh)
    except (ValueError, TypeError):
        min_thresh = 0.0

    for p in row.get("vsin_picks", []):
        s = p.get("score")
        if s is not None and s != "-":
            try:
                f_s = float(s)
                if f_s > 0 and (min_thresh <= 0 or f_s >= min_thresh):
                    return True
            except (ValueError, TypeError):
                pass
    for m in row.get("markets", []):
        bsc = m.get("betsy_ai_score")
        if bsc is not None:
            try:
                f_b = float(bsc)
                if f_b > 0 and (min_thresh <= 0 or f_b >= min_thresh):
                    return True
            except (ValueError, TypeError):
                pass
        vsc = m.get("vsin_ai_score")
        if vsc is not None:
            try:
                f_v = float(vsc)
                if f_v > 0 and (min_thresh <= 0 or f_v >= min_thresh):
                    return True
            except (ValueError, TypeError):
                pass
    return False


def is_unanimous_vsin_game(row):
    for m in row.get("markets", []):
        cons = m.get("vsin_consensus")
        if cons and cons.get("agrees") and m.get("vsin_consensus_side"):
            return True
    return False


def prepare_ai_filter_rows(rows, threshold=7.77):
    """
    When filter=ai is active:
    1. Keeps all games that have at least one AI grade (> 0).
    2. If a game has plays on opposite sides of 7.77 (e.g. Total >= 7.77 and Spread < 7.77),
       duplicates the row so one copy is shown in the >= 7.77 group and one copy is shown
       in the < 7.77 group.
    3. Sorts each group descending by AI score.
    4. Marks is_last_above_ai_line on the last row of the >= 7.77 group.
    """
    top_rows = []
    below_rows = []

    for r in rows:
        high_scores = []
        low_scores = []
        for m in r.get("markets", []):
            for k in ("betsy_ai_score", "vsin_ai_score"):
                v = m.get(k)
                if v is not None:
                    try:
                        f_v = float(v)
                        if f_v >= threshold:
                            high_scores.append(f_v)
                        elif f_v > 0:
                            low_scores.append(f_v)
                    except (ValueError, TypeError):
                        pass

        for p in r.get("vsin_picks", []):
            s = p.get("score")
            if s is not None and s != "-":
                try:
                    f_s = float(s)
                    if f_s >= threshold:
                        high_scores.append(f_s)
                    elif f_s > 0:
                        low_scores.append(f_s)
                except (ValueError, TypeError):
                    pass

        if high_scores and low_scores:
            r_top = dict(r)
            r_top["ai_sort_score"] = max(high_scores)
            r_top["ai_is_duplicate"] = True
            r_top["ai_display_tier"] = "top"
            top_rows.append(r_top)

            r_below = dict(r)
            r_below["ai_sort_score"] = max(low_scores)
            r_below["ai_is_duplicate"] = True
            r_below["ai_display_tier"] = "below"
            below_rows.append(r_below)
        elif high_scores:
            r_top = dict(r)
            r_top["ai_sort_score"] = max(high_scores)
            r_top["ai_display_tier"] = "top"
            top_rows.append(r_top)
        elif low_scores:
            r_below = dict(r)
            r_below["ai_sort_score"] = max(low_scores)
            r_below["ai_display_tier"] = "below"
            below_rows.append(r_below)

    top_rows.sort(key=lambda x: -x.get("ai_sort_score", 0.0))
    below_rows.sort(key=lambda x: -x.get("ai_sort_score", 0.0))

    if top_rows and below_rows:
        top_rows[-1]["is_last_above_ai_line"] = True

    return top_rows + below_rows


def parse_top_signal_threshold(thresh):
    """
    Parses a top signal threshold string or numeric value into (pos_thresh, neg_thresh).
    Supports:
    - '80_85' -> (80.0, -85.0)  [meaning gap >= +80 (Home/Over) or gap <= -85 (Away/Under)]
    - '75_85' -> (75.0, -85.0)
    - '70_85' -> (70.0, -85.0)
    - '90_85' -> (90.0, -85.0)
    - '85_75' -> (85.0, -75.0)
    - '85_85' or '85' or 85 -> (85.0, -85.0)
    """
    if thresh is None:
        return (85.0, -85.0)
    str_val = str(thresh).strip()
    if "_" in str_val:
        parts = str_val.split("_")
        try:
            p_pos = abs(float(parts[0]))
            p_neg = -abs(float(parts[1]))
            return (p_pos, p_neg)
        except (ValueError, IndexError):
            pass
    try:
        val = abs(float(thresh))
        return (val, -val)
    except (ValueError, TypeError):
        return (85.0, -85.0)


def is_top_signal_game(row, thresh=85):
    pos_thresh, neg_thresh = parse_top_signal_threshold(thresh)
    min_combined_side = pos_thresh * (125.0 / 85.0)
    min_tt = pos_thresh * (150.0 / 85.0)

    # 1. Any individual market gap >= pos_thresh or <= neg_thresh
    for m in row.get("markets", []):
        gap = m.get("combined_gap")
        if gap is not None:
            f_gap = float(gap)
            if f_gap >= pos_thresh or f_gap <= neg_thresh:
                return True

    # 2. Combined side gap or Team total gap
    markets = row.get("markets", [])
    spread_m = markets[0] if len(markets) > 0 else None
    ml_m = markets[1] if len(markets) > 1 else None
    total_m = markets[2] if len(markets) > 2 else None

    sp_gap = spread_m.get("combined_gap") if spread_m else None
    ml_gap = ml_m.get("combined_gap") if ml_m else None
    tot_gap = total_m.get("combined_gap") if total_m else None

    if sp_gap is not None and ml_gap is not None:
        side_sum = float(sp_gap) + float(ml_gap)
        if side_sum >= min_combined_side or side_sum <= -min_combined_side:
            return True
        if tot_gap is not None and (abs(side_sum) + abs(float(tot_gap))) >= min_tt:
            return True

    return False


def parse_market_line_number(market):
    if not market:
        return 0.0
    line_val = market.get("line")
    if line_val is not None:
        try:
            return float(line_val)
        except (ValueError, TypeError):
            pass
    line_lbl = str(market.get("line_label") or "")
    try:
        return float(line_lbl.replace("+", "").strip())
    except (ValueError, TypeError):
        return 0.0


def evaluate_combined_signal_game(row, min_combined_side=100, min_tt=175, min_sources=1, min_individual_gap=85):
    try:
        min_side_val = float(min_combined_side)
    except (ValueError, TypeError):
        min_side_val = 100.0
    try:
        min_tt_val = float(min_tt)
    except (ValueError, TypeError):
        min_tt_val = 150.0
    try:
        min_src = int(min_sources)
    except (ValueError, TypeError):
        min_src = 1
    try:
        min_indiv_val = float(min_individual_gap)
    except (ValueError, TypeError):
        min_indiv_val = 85.0

    markets = row.get("markets", [])
    spread_m = next((m for m in markets if m.get("key") == "spread"), None)
    ml_m = next((m for m in markets if m.get("key") == "moneyline"), None)
    total_m = next((m for m in markets if m.get("key") == "total"), None)

    home_team = row.get("home_team") or "Home"
    away_team = row.get("away_team") or "Away"

    # 1. Check for individual market gaps >= min_indiv_val (default 85)
    # If any individual gap >= 85, it supercedes combined plays as the main play(s).
    # If there are two individual >=85s in the same game, both are counted as main plays.
    indiv_plays = []
    for m in markets:
        m_key = m.get("key")
        gap = m.get("combined_gap")
        src_cnt = m.get("source_count", 0)
        sharp_pick = m.get("sharp_pick")
        winning_side = m.get("winning_side")
        if gap is not None and abs(float(gap)) >= min_indiv_val and src_cnt >= min_src and sharp_pick:
            outcome = None
            if winning_side:
                outcome = "win" if (sharp_pick == winning_side) else "loss"

            if m_key == "spread":
                pick_team = home_team if sharp_pick == "home" else away_team
                badge_text = f"🔥 Top Signal: Spread ({pick_team})"
            elif m_key == "moneyline":
                pick_team = home_team if sharp_pick == "home" else away_team
                badge_text = f"🔥 Top Signal: ML ({pick_team})"
            elif m_key == "total":
                badge_text = f"🔥 Top Signal: Total {sharp_pick.upper()}"
            else:
                badge_text = f"🔥 Top Signal: {m_key.title()} {sharp_pick}"

            indiv_plays.append({
                "market_key": m_key,
                "chosen_type": "individual",
                "recommended_pick": sharp_pick,
                "badge_text": badge_text,
                "outcome": outcome,
                "gap": float(gap),
                "source_count": src_cnt,
            })

    if indiv_plays:
        indiv_plays.sort(key=lambda x: abs(x["gap"]), reverse=True)
        primary = indiv_plays[0]
        return {
            "qualifies": True,
            "chosen_type": "individual",
            "chosen_market_key": primary["market_key"],
            "recommended_pick": primary["recommended_pick"],
            "badge_text": primary["badge_text"],
            "outcome": primary["outcome"],
            "plays": indiv_plays,
        }

    # 2. No individual >= 85 gap: Evaluate standard Combined Side & TT signals
    sp_src = spread_m.get("source_count", 0) if spread_m else 0
    ml_src = ml_m.get("source_count", 0) if ml_m else 0
    tot_src = total_m.get("source_count", 0) if total_m else 0

    sp_gap = spread_m.get("combined_gap") if (spread_m and sp_src >= min_src) else None
    ml_gap = ml_m.get("combined_gap") if (ml_m and ml_src >= min_src) else None
    tot_gap = total_m.get("combined_gap") if (total_m and tot_src >= min_src) else None

    combined_side_gap = None
    if sp_gap is not None and ml_gap is not None:
        combined_side_gap = float(sp_gap) + float(ml_gap)
    elif sp_gap is not None:
        combined_side_gap = float(sp_gap)
    elif ml_gap is not None:
        combined_side_gap = float(ml_gap)

    side_qualifies = False
    side_excess = -1.0
    if combined_side_gap is not None:
        side_mag = abs(combined_side_gap)
        if side_mag >= min_side_val:
            side_qualifies = True
            side_excess = side_mag - min_side_val

    tt_qualifies = False
    tt_excess = -1.0
    if combined_side_gap is not None and tot_gap is not None:
        tt_mag = abs(combined_side_gap) + abs(float(tot_gap))
        if tt_mag >= min_tt_val:
            tt_qualifies = True
            tt_excess = tt_mag - min_tt_val

    if not side_qualifies and not tt_qualifies:
        return {
            "qualifies": False,
            "chosen_type": None,
            "chosen_market_key": None,
            "recommended_pick": None,
            "badge_text": None,
            "outcome": None,
            "plays": [],
        }

    # If both qualify, choose the one that exceeds the threshold more
    if side_qualifies and tt_qualifies:
        chosen_type = "tt" if (tt_excess > side_excess) else "side"
    elif tt_qualifies:
        chosen_type = "tt"
    else:
        chosen_type = "side"

    if chosen_type == "side":
        chosen_market_key = "spread"
        recommended_pick = "home" if combined_side_gap > 0 else "away"
        pick_team = home_team if recommended_pick == "home" else away_team
        badge_text = f"*Combined Side/ATS ({pick_team})"

        outcome = None
        spread_winning = spread_m.get("winning_side") if spread_m else None
        if spread_winning:
            outcome = "win" if (recommended_pick == spread_winning) else "loss"

        play_obj = {
            "market_key": chosen_market_key,
            "chosen_type": "side",
            "recommended_pick": recommended_pick,
            "badge_text": badge_text,
            "outcome": outcome,
        }
        return {
            "qualifies": True,
            "chosen_type": "side",
            "chosen_market_key": chosen_market_key,
            "recommended_pick": recommended_pick,
            "badge_text": badge_text,
            "outcome": outcome,
            "plays": [play_obj],
        }
    else:  # chosen_type == "tt"
        chosen_market_key = "total"
        raw_tot_gap = float(tot_gap)
        if combined_side_gap > 0 and raw_tot_gap > 0:
            target_team_key = "home"
            target_dir = "over"
        elif combined_side_gap > 0 and raw_tot_gap < 0:
            target_team_key = "away"
            target_dir = "under"
        elif combined_side_gap < 0 and raw_tot_gap > 0:
            target_team_key = "away"
            target_dir = "over"
        else:  # combined_side_gap < 0 and raw_tot_gap < 0
            target_team_key = "home"
            target_dir = "under"

        target_team_name = home_team if target_team_key == "home" else away_team
        recommended_pick = target_dir
        badge_text = f"*Combined TT: {target_team_name} {target_dir.upper()}"

        outcome = None
        away_score = row.get("away_score")
        home_score = row.get("home_score")
        if away_score is not None and home_score is not None:
            try:
                a_sc = float(away_score)
                h_sc = float(home_score)
                tot_line = parse_market_line_number(total_m)
                spd_line = parse_market_line_number(spread_m)

                if tot_line <= 0:
                    tot_line = a_sc + h_sc

                implied_home_tt = (tot_line - spd_line) / 2.0
                implied_away_tt = (tot_line + spd_line) / 2.0

                actual_score = h_sc if target_team_key == "home" else a_sc
                tt_line = implied_home_tt if target_team_key == "home" else implied_away_tt

                if target_dir == "over":
                    if actual_score > tt_line:
                        outcome = "win"
                    elif actual_score < tt_line:
                        outcome = "loss"
                    else:
                        outcome = "push"
                else:  # target_dir == "under"
                    if actual_score < tt_line:
                        outcome = "win"
                    elif actual_score > tt_line:
                        outcome = "loss"
                    else:
                        outcome = "push"
            except Exception:
                pass

        if outcome is None:
            tot_winning = total_m.get("winning_side") if total_m else None
            if tot_winning:
                outcome = "win" if (recommended_pick == tot_winning) else "loss"

        play_obj = {
            "market_key": chosen_market_key,
            "chosen_type": "tt",
            "recommended_pick": recommended_pick,
            "badge_text": badge_text,
            "outcome": outcome,
        }
        return {
            "qualifies": True,
            "chosen_type": "tt",
            "chosen_market_key": chosen_market_key,
            "recommended_pick": recommended_pick,
            "badge_text": badge_text,
            "outcome": outcome,
            "plays": [play_obj],
        }


def is_combined_signal_game(row, min_combined_side=100, min_tt=150, min_sources=1, min_individual_gap=85):
    return evaluate_combined_signal_game(
        row,
        min_combined_side=min_combined_side,
        min_tt=min_tt,
        min_sources=min_sources,
        min_individual_gap=min_individual_gap,
    )["qualifies"]


def impute_three_way_soccer_moneyline(home_ml, round_to_5=True):
    """
    Imputes 3-way moneyline odds for the road team in a soccer match
    given the home team's moneyline odds.
    
    Soccer is a 3-way market: Home Win, Draw, Away Win.
    The sum of implied probabilities includes a bookmaker overround (~1.05 - 1.07).
    Draw probability typically ranges from ~14% (heavy favorite) to ~28.5% (balanced match).
    """
    if home_ml is None:
        return 0.0
    try:
        h_ml = float(home_ml)
    except (ValueError, TypeError):
        return 0.0

    if h_ml == 0.0:
        return 0.0

    # Implied probability of Home win
    if h_ml < 0:
        p_h = -h_ml / (-h_ml + 100.0)
    else:
        p_h = 100.0 / (h_ml + 100.0)

    # In soccer, balanced match has p_h ~ 0.38 (accounting for modest home advantage).
    # Draw probability decreases as the favorite's dominance increases.
    imbalance = abs(p_h - 0.38)
    p_d = max(0.12, min(0.29, 0.285 - 0.24 * imbalance))

    # Total market implied probability with typical ~1.06 overround (vig)
    # p_h + p_d + p_a = 1.06
    p_a = max(0.02, 1.06 - p_h - p_d)

    # Convert away implied probability back to American odds
    if p_a >= 0.50:
        a_ml = - (p_a / (1.0 - p_a)) * 100.0
    else:
        a_ml = ((1.0 - p_a) / p_a) * 100.0

    if round_to_5:
        a_ml = round(a_ml / 5.0) * 5.0
    else:
        a_ml = float(round(a_ml))

    return a_ml


def _resolve_game_moneyline_odds(row):
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else row
    # close_ml_pk, line_moneyline_dk, and close_ml are all HOME team moneyline
    pk_home = raw.get("close_ml_pk")
    if pk_home is None or pk_home == 0:
        pk_home = raw.get("line_moneyline_dk")
    if pk_home is None or pk_home == 0:
        pk_home = raw.get("close_ml")

    away_odds, home_odds = None, None
    if pk_home is not None and pk_home != 0:
        try:
            val = float(pk_home)
            if 1.01 <= val <= 20.0:
                if val < 2.0:
                    home_odds = - round(100.0 / (val - 1.0))
                else:
                    home_odds = round((val - 1.0) * 100.0)
            else:
                home_odds = val
        except (ValueError, TypeError):
            pass

    # If an explicit away moneyline is present in raw, use it
    explicit_away = raw.get("line_moneyline_away_dk") or raw.get("close_ml_away_pk")
    if explicit_away is not None and explicit_away != 0:
        try:
            val = float(explicit_away)
            if 1.01 <= val <= 20.0:
                if val < 2.0:
                    away_odds = - round(100.0 / (val - 1.0))
                else:
                    away_odds = round((val - 1.0) * 100.0)
            else:
                away_odds = val
        except (ValueError, TypeError):
            pass

    sport = (raw.get("sport") or raw.get("sport_prefix") or "").upper().strip()
    is_soccer = sport in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport.startswith("SOC")

    if home_odds is not None and away_odds is None:
        if home_odds == 0:
            away_odds = 0
        elif is_soccer:
            away_odds = impute_three_way_soccer_moneyline(home_odds)
        elif abs(home_odds) <= 105:
            away_odds = -home_odds
        elif home_odds > 0:
            # Home is underdog (+X), away is favorite (-) with 10% vig
            away_odds = - round(home_odds * 1.10)
        else:
            # Home is favorite (-X), away is underdog (+) with 10% vig (e.g. -195 -> +175)
            val = abs(home_odds) * 0.90
            away_odds = float(int(val)) if (val - int(val) == 0.5) else float(round(val))
    elif away_odds is not None and home_odds is None:
        if away_odds == 0:
            home_odds = 0
        elif is_soccer:
            home_odds = impute_three_way_soccer_moneyline(away_odds)
        elif abs(away_odds) <= 105:
            home_odds = -away_odds
        elif away_odds > 0:
            home_odds = - float(round(away_odds * 1.10))
        else:
            val = abs(away_odds) * 0.90
            home_odds = float(int(val)) if (val - int(val) == 0.5) else float(round(val))

    return away_odds, home_odds


NBA_PRESEASON_START = os.environ.get("NBA_PRESEASON_START", "2026-10-01")
NBA_REGULAR_SEASON_START = os.environ.get("NBA_REGULAR_SEASON_START", "2026-10-20")


def _extract_game_date(row, raw=None):
    dt = row.get("raw_date") or row.get("date")
    if dt is None and isinstance(raw, dict):
        dt = raw.get("date")
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt.date()
    if isinstance(dt, date):
        return dt
    if isinstance(dt, str):
        try:
            return datetime.fromisoformat(dt[:10]).date()
        except Exception:
            pass
    return None


def is_nba_preseason_game(dt):
    if not dt:
        return False
    if isinstance(dt, datetime):
        dt = dt.date()
    elif isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt[:10]).date()
        except Exception:
            return False
    elif not isinstance(dt, date):
        return False

    try:
        start = datetime.strptime(os.environ.get("NBA_PRESEASON_START", NBA_PRESEASON_START), "%Y-%m-%d").date()
        end = datetime.strptime(os.environ.get("NBA_REGULAR_SEASON_START", NBA_REGULAR_SEASON_START), "%Y-%m-%d").date()
        if start <= dt < end:
            return True
    except Exception:
        pass
    # Support 2025 preseason historical window (Oct 1 - Oct 21, 2025)
    if date(2025, 10, 1) <= dt <= date(2025, 10, 21):
        return True
    return False


def evaluate_decision_tree_game(row, ruleset="default", min_sources=2):
    """
    Evaluates games against Decision Tree optimal leaves:
    - High-Volume / Multi-Sport (MLB, NBA, NFL, etc.):
        * Leaf 19 (Sharp Steam Convergence): 🌳 🍃 19 (87% Win)
        * Leaf 21 (Contrarian Public Fade): 🌳 🍃 21 (89% Win)
    - Tennis Symmetrized Dual-Source Decision Tree:
        * Rule 1 (Dual Underdog Steam): 🌳 🎾 1 (70% Win, +117% ROI)
        * Rule 2 (DK Public Fade Dog): 🌳 🎾 2 (71% Win, +72% ROI)
        * Rule 5 (Contrarian Fade Public Under): 🌳 🎾 5 (61% Win, +17% ROI)
        # Rule 3 (Unanimous Chalk): Disabled per user request
        # Rule 4 (Tennis Over Steam): Disabled per user request (LM orientation fix)
    - NBA Preseason Model:
        * Gap 10+ with Line Movement of 2%+ the same way: 🌳 🏀 Preseason Gap+LM (23-10)
    """
    # Minimum $30K Volume Filter (matches alert threshold and board actionable filter; bypassed for health edge & NBA preseason)
    if isinstance(row.get("raw"), dict):
        raw = {**row["raw"], **{k: v for k, v in row.items() if k not in ("raw", "markets") and v is not None}}
    else:
        raw = row
    raw_vol = 0.0
    for key in ("raw_wager_sum", "wager_sum"):
        v = row.get(key) if key in row else (raw.get(key) if isinstance(raw, dict) else None)
        if v is not None:
            try:
                raw_vol = float(v)
                break
            except (ValueError, TypeError):
                pass

    pk_vol = 0.0
    for key in ("raw_total_wagered_pk", "total_wagered_pk"):
        v = row.get(key) if key in row else (raw.get(key) if isinstance(raw, dict) else None)
        if v is not None:
            try:
                pk_vol = float(v)
                break
            except (ValueError, TypeError):
                pass

    volume = max(raw_vol, pk_vol)
    has_health_edge = (row.get("health_diff") is not None and abs(float(row["health_diff"])) >= 5.0)

    sport_code = (row.get("sport") or row.get("sport_prefix") or (raw.get("sport") if isinstance(raw, dict) else "") or "").upper()
    game_date = _extract_game_date(row, raw)
    is_nba_pre = (sport_code == "NBA" and (is_nba_preseason_game(game_date) or bool(row.get("is_nba_preseason") or (raw.get("is_nba_preseason") if isinstance(raw, dict) else False))))
    is_tennis = sport_code in ("TEN", "TENNIS", "ATP", "WTA") or sport_code.startswith("TEN")
    is_soccer = sport_code in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_code.startswith("SOC")
    is_euro = sport_code in ("EUR", "EURO", "EUROLEAGUE") or sport_code.startswith("EUR")
    is_cbb = sport_code in ("CBB", "NCAAB") or sport_code.startswith(("CBB", "NCAAB"))

    min_vol_threshold = 0.0 if (is_soccer or is_euro or is_cbb or has_health_edge or is_nba_pre) else (15000.0 if is_tennis else 30000.0)
    if volume < min_vol_threshold:
        return {"qualifies": False, "plays": []}

    markets = row.get("markets", [])
    if not markets:
        norm = normalize_board_row(raw)
        markets = norm.get("markets", [])
        row = norm

    sport_code = (row.get("sport") or row.get("sport_prefix") or "").upper()
    is_tennis = is_tennis or sport_code in ("TEN", "TENNIS", "ATP", "WTA") or sport_code.startswith("TEN")
    is_soccer = is_soccer or sport_code in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_code.startswith("SOC")
    is_euro = is_euro or sport_code in ("EUR", "EURO", "EUROLEAGUE") or sport_code.startswith("EUR")
    is_cbb = is_cbb or sport_code in ("CBB", "NCAAB") or sport_code.startswith(("CBB", "NCAAB"))

    # 🎾 TENNIS DECISION TREE RULES (Moneyline Rules 1, 2, 9, 10 & Totals Rules 4, 5)
    if is_tennis:
        tennis_plays = []

        # --- A. Tennis Moneyline Rules ---
        ml_m = next((m for m in markets if m.get("key") == "moneyline"), None)
        if ml_m:
            sources = ml_m.get("sources", [])
            pk_src = next((s for s in sources if s.get("key") in ("pk", "pikkit") or s.get("label") in ("Pikkit", "Public Syndicate Data")), None)
            dk_src = next((s for s in sources if s.get("key") in ("dk", "draftkings") or s.get("label") in ("DK", "DraftKings", "Public Book 1")), None)
            ci_src = next((s for s in sources if s.get("key") in ("circa",) or s.get("label") in ("Circa", "Sharp Book 1")), None)
            sb_src = next((s for s in sources if s.get("key") in ("sbd",) or s.get("label") in ("SBD", "Small Stakes Book 1")), None)

            pk_tix_val = (pk_src["tickets"] if pk_src and pk_src.get("tickets") is not None else ((100.0 - float(raw.get("tickets_pk_ml"))) if raw.get("tickets_pk_ml") is not None else None))
            pk_cash_val = (pk_src["cash"] if pk_src and pk_src.get("cash") is not None else ((100.0 - float(raw.get("cash_pk_ml"))) if raw.get("cash_pk_ml") is not None else None))
            has_pk = (pk_tix_val is not None and pk_cash_val is not None)
            pk_tix_a = float(pk_tix_val) if pk_tix_val is not None else 50.0
            pk_cash_a = float(pk_cash_val) if pk_cash_val is not None else 50.0
            pk_gap_a = pk_cash_a - pk_tix_a
            pk_tix_h = 100.0 - pk_tix_a
            pk_cash_h = 100.0 - pk_cash_a
            pk_gap_h = pk_cash_h - pk_tix_h

            dk_tix_val = (dk_src["tickets"] if dk_src and dk_src.get("tickets") is not None else raw.get("tickets_dk_ml"))
            dk_cash_val = (dk_src["cash"] if dk_src and dk_src.get("cash") is not None else raw.get("cash_dk_ml"))
            has_dk = (dk_tix_val is not None and dk_cash_val is not None)
            dk_tix_a = float(dk_tix_val) if dk_tix_val is not None else 50.0
            dk_cash_a = float(dk_cash_val) if dk_cash_val is not None else 50.0
            dk_gap_a = dk_cash_a - dk_tix_a
            dk_tix_h = 100.0 - dk_tix_a
            dk_cash_h = 100.0 - dk_cash_a
            dk_gap_h = dk_cash_h - dk_tix_h

            ci_tix_val = (ci_src["tickets"] if ci_src and ci_src.get("tickets") is not None else raw.get("tickets_circa_ml"))
            ci_cash_val = (ci_src["cash"] if ci_src and ci_src.get("cash") is not None else raw.get("cash_circa_ml"))
            ci_gap_a = (float(ci_cash_val) - float(ci_tix_val)) if (ci_tix_val is not None and ci_cash_val is not None) else None
            ci_gap_h = (-ci_gap_a) if ci_gap_a is not None else None

            sb_tix_val = (sb_src["tickets"] if sb_src and sb_src.get("tickets") is not None else raw.get("tickets_sbd_ml"))
            sb_cash_val = (sb_src["cash"] if sb_src and sb_src.get("cash") is not None else raw.get("cash_sbd_ml"))
            sb_gap_a = (float(sb_cash_val) - float(sb_tix_val)) if (sb_tix_val is not None and sb_cash_val is not None) else None
            sb_gap_h = (-sb_gap_a) if sb_gap_a is not None else None

            lm_ml_raw = raw.get("lm_ml_change_pk") if (isinstance(raw, dict) and raw.get("lm_ml_change_pk") is not None) else row.get("lm_ml_change_pk")
            try:
                lm_ml = float(lm_ml_raw) if lm_ml_raw is not None else 0.0
            except (ValueError, TypeError):
                lm_ml = 0.0

            away_odds, home_odds = _resolve_game_moneyline_odds(row)
            if home_odds is None and away_odds is None:
                line_lbl = ml_m.get("line_label")
                if line_lbl and line_lbl != "-":
                    try:
                        val = float(str(line_lbl).replace("+", "").strip())
                        home_odds = val
                        away_odds = - (home_odds + 20) if home_odds > 0 else (abs(home_odds) - 20)
                    except (ValueError, TypeError):
                        pass

            h_odds = home_odds
            a_odds = away_odds
            win_side = ml_m.get("winning_side")

            sides_to_check = [
                ("home", h_odds, pk_cash_h, pk_tix_h, pk_gap_h, dk_cash_h, dk_tix_h, dk_gap_h, ci_gap_h, sb_gap_h, lm_ml),
                ("away", a_odds, pk_cash_a, pk_tix_a, pk_gap_a, dk_cash_a, dk_tix_a, dk_gap_a, ci_gap_a, sb_gap_a, -lm_ml),
            ]

            for side, odds, pk_cash, pk_tix, pk_gap, dk_cash, dk_tix, dk_gap, ci_gap, sb_gap, side_lm in sides_to_check:
                leaf_id = None
                leaf_type = ""
                leaf_title = ""
                badge_text = ""
                leaf_badge = ""
                is_pp_play = False

                comb_ml_gap = (pk_gap if has_pk else 0.0) + (dk_gap if has_dk else 0.0)
                active_tix = [t for t, has_s in ((pk_tix, has_pk), (dk_tix, has_dk)) if has_s]
                avg_side_tix = (sum(active_tix) / len(active_tix)) if active_tix else 50.0

                if side_lm >= 1.95 and avg_side_tix < 50.0:
                    lm_note = f"{side_lm:+.1f}% RLM/Steam (vs {100.0 - avg_side_tix:.0f}% Opp Tix)"
                elif side_lm >= 2.0:
                    lm_note = f"{side_lm:+.1f}% LM Steam"
                elif side_lm > 0.05:
                    lm_note = f"{side_lm:+.1f}% LM"
                elif side_lm < -0.05:
                    lm_note = f"{side_lm:+.1f}% RLM Against"
                else:
                    lm_note = "0.0% LM"

                if 25.0 <= comb_ml_gap <= 40.0:
                    gap_note = f"Sweet-Spot +{comb_ml_gap:.0f}% Gap"
                else:
                    gap_note = f"+{comb_ml_gap:.0f}% Comb Gap"

                # Guard against Tennis Favorites that may be playing hurt / compromised:
                # Multiple factors indicate a favorite could be playing hurt:
                #   1) Reverse line movement drifting against the favorite (side_lm < -2.0%)
                #   2) DK sharp cash fading the favorite (dk_gap < -5.0%)
                #   3) Circa or SBD sharp money fading the favorite (ci_gap < 0 or sb_gap < -10.0)
                is_fav_hurt_risk = bool(
                    odds is not None
                    and odds < 0
                    and (
                        side_lm < -2.0
                        or (has_dk and dk_gap < -5.0)
                        or (ci_gap is not None and ci_gap < 0.0)
                        or (sb_gap is not None and sb_gap < -10.0)
                    )
                )

                # Rule 1: Dual-Sharp Underdog Steam (70.4% Win, +116.7% ROI)
                # Loosened: also qualifies when PK gap >= 5% and DK gap >= 20% (or PK+DK >= 25% with both >= 5%)
                if odds is not None and odds > 100 and (
                    (pk_gap >= 10.0 and dk_gap >= 5.0)
                    or (has_pk and has_dk and pk_gap >= 5.0 and (dk_gap >= 20.0 or (dk_gap >= 5.0 and comb_ml_gap >= 25.0)))
                ):
                    leaf_id = "dog_steam"
                    leaf_type = "steam"
                    leaf_title = "Dual Underdog Steam"
                    leaf_badge = "🌳 🎾 Underdog Steam"
                    badge_text = f"🌳 🎾 Dual Underdog Steam (70% Win, +117% ROI • {gap_note} • {lm_note})"

                # Rule 2: DK Public Fade Underdog (70.8% Win, +72.3% ROI)
                # Loosened: odds up to +350, and allows PK gap >= 5% when DK gap >= 15% (or PK gap >= 10%)
                elif odds is not None and (115 <= odds <= 350) and dk_tix <= 35.0 and (
                    pk_gap >= 10.0 or (pk_gap >= 5.0 and dk_gap >= 15.0)
                ):
                    leaf_id = "fade_dog"
                    leaf_type = "fade"
                    leaf_title = "DK Public Fade Dog"
                    leaf_badge = "🌳 🎾 Public Fade Dog"
                    badge_text = f"🌳 🎾 DK Public Fade Dog (71% Win, +72% ROI • {gap_note} • {lm_note})"

                # Rule 9: Short Favorite (-200..-101) DK Public Fade + Pikkit Sharp (75.8% Win, +26.9% ROI)
                # Excludes favorites showing hurt/compromised market factors (negative LM or book fade)
                elif (
                    odds is not None
                    and (-200 <= odds < 0)
                    and not is_fav_hurt_risk
                    and has_dk
                    and has_pk
                    and dk_tix <= 45.0
                    and pk_gap >= 10.0
                    and dk_gap >= 0.0
                ):
                    leaf_id = "Ten_ShortFav_DKFade"
                    leaf_type = "fade"
                    leaf_title = "Tennis Short Favorite DK Public Fade"
                    leaf_badge = "🌳 🎾 Short Fav DK Fade"
                    badge_text = f"🌳 🎾 Short Fav DK Fade (76% Win, +27% ROI • {gap_note} • {lm_note})"

                # Rule 10: Competitive ML (-200..+200) Pikkit Sharp Gap + Line Steam (74.5% Win, +43.0% ROI)
                elif odds is not None and (-200 <= odds <= 200) and has_pk and pk_gap >= 15.0 and side_lm >= 5.0:
                    leaf_id = "Ten_SharpSteam_LM"
                    leaf_type = "steam"
                    leaf_title = "Tennis Sharp Gap + Line Steam ML"
                    leaf_badge = "🌳 🎾 Sharp Gap + Steam ML"
                    badge_text = f"🌳 🎾 Sharp Gap + Steam ML (75% Win, +43% ROI • {gap_note} • {lm_note})"

                if leaf_id is not None:
                    outcome = None
                    if win_side:
                        outcome = "win" if (side == win_side) else "loss"

                    tennis_plays.append({
                        "market_key": "moneyline",
                        "chosen_type": "decision_tree",
                        "leaf_id": leaf_id,
                        "leaf_type": leaf_type,
                        "leaf_title": leaf_title,
                        "leaf_badge": leaf_badge,
                        "recommended_pick": side,
                        "badge_text": badge_text,
                        "outcome": outcome,
                        "is_tennis_dt": True,
                        "is_pp_dt": is_pp_play,
                    })

        # --- B. Tennis Totals Rules ---
        tot_m = next((m for m in markets if m.get("key") == "total"), None)
        if tot_m:
            sources_tot = tot_m.get("sources", [])
            pk_tot_src = next((s for s in sources_tot if s.get("key") in ("pk", "pikkit")), None)

            pk_tot_tix = pk_tot_src["tickets"] if pk_tot_src and pk_tot_src.get("tickets") is not None else raw.get("tickets_pk_t")
            pk_tot_cash = pk_tot_src["cash"] if pk_tot_src and pk_tot_src.get("cash") is not None else raw.get("cash_pk_t")

            if pk_tot_tix is not None and pk_tot_cash is not None:
                pk_t_tix = float(pk_tot_tix)
                pk_t_cash = float(pk_tot_cash)
                pk_t_gap = pk_t_cash - pk_t_tix
                lm_pk = float(raw.get("lm_total_change_pk") or 0.0)

                win_total_side = tot_m.get("winning_side")

                if lm_pk >= 1.95 and pk_t_tix < 50.0:
                    tot_lm_note = f"{lm_pk:+.1f}% RLM/Steam → Over (vs {100.0 - pk_t_tix:.0f}% Under Tix)"
                elif lm_pk >= 2.0:
                    tot_lm_note = f"{lm_pk:+.1f}% LM Steam → Over"
                elif lm_pk > 0.05:
                    tot_lm_note = f"{lm_pk:+.1f}% LM → Over"
                elif lm_pk < -0.05:
                    tot_lm_note = f"{lm_pk:+.1f}% RLM Against Over"
                else:
                    tot_lm_note = "0.0% LM"

                if 25.0 <= pk_t_gap <= 40.0:
                    tot_gap_note = f"Sweet-Spot +{pk_t_gap:.0f}% Over Gap"
                else:
                    tot_gap_note = f"+{pk_t_gap:.0f}% Over Gap"

                tot_leaf_id = None
                tot_leaf_type = ""
                tot_leaf_title = ""
                tot_badge_text = ""
                tot_leaf_badge = ""

                # Rule 5: Contrarian Public Fade Over (61% Win, +17% ROI)
                # Public heavily on Under (Over tickets <= 25%), but sharp cash on Over (gap >= 10%)
                if pk_t_tix <= 25.0 and pk_t_gap >= 10.0:
                    tot_leaf_id = "fade_under"
                    tot_leaf_type = "fade"
                    tot_leaf_title = "Contrarian Fade Public Under"
                    tot_leaf_badge = "🌳 🎾 Fade Public Under"
                    tot_badge_text = f"🌳 🎾 Contrarian Fade Public Under (61% Win, +17% ROI • {tot_gap_note} • {tot_lm_note})"

                # Rule 4 (Loosened): Tennis Over Sweet-Spot Steam (59% Win overall, 75% Win with 10%+ Over LM)
                # Public on Under (Over tickets <= 40%) with strong Pikkit Over cash gap (>= 25% + 5% Over LM, or >= 30% Over gap)
                elif pk_t_tix <= 40.0 and ((pk_t_gap >= 25.0 and lm_pk >= 5.0) or pk_t_gap >= 30.0):
                    tot_leaf_id = "over_steam"
                    tot_leaf_type = "steam"
                    tot_leaf_title = "Tennis Over Sweet-Spot Steam"
                    tot_leaf_badge = "🌳 🎾 Over Sweet-Spot"
                    tot_badge_text = f"🌳 🎾 Tennis Over Sweet-Spot Steam (59% Win, +19% ROI • {tot_gap_note} • {tot_lm_note})"

                if tot_leaf_id is not None:
                    outcome = None
                    if win_total_side:
                        outcome = "win" if (win_total_side == "over") else ("push" if win_total_side == "push" else "loss")

                    tennis_plays.append({
                        "market_key": "total",
                        "chosen_type": "decision_tree",
                        "leaf_id": tot_leaf_id,
                        "leaf_type": tot_leaf_type,
                        "leaf_title": tot_leaf_title,
                        "leaf_badge": tot_leaf_badge,
                        "recommended_pick": "over",
                        "badge_text": tot_badge_text,
                        "outcome": outcome,
                        "is_tennis_dt": True,
                    })

        if tennis_plays:
            return {
                "qualifies": True,
                "chosen_type": "decision_tree",
                "plays": tennis_plays,
                "chosen_market_key": tennis_plays[0]["market_key"],
                "recommended_pick": tennis_plays[0]["recommended_pick"],
                "badge_text": tennis_plays[0]["badge_text"],
                "leaf_id": tennis_plays[0]["leaf_id"],
                "leaf_badge": tennis_plays[0]["leaf_badge"],
                "leaf_title": tennis_plays[0]["leaf_title"],
                "outcome": tennis_plays[0]["outcome"],
            }
        return {"qualifies": False, "plays": []}

    qualifying_plays = []

    # 🏀 EUROLEAGUE (EUR) DECISION TREE RULES (101-59 ATS, 63.1% Win, +20.5% ROI across 540 games)
    if is_euro:
        sp_m_eur = next((m for m in markets if m.get("key") == "spread"), None)
        ml_m_eur = next((m for m in markets if m.get("key") == "moneyline"), None)

        sp_line_eur = parse_market_line_number(sp_m_eur) if sp_m_eur else 0.0
        if sp_line_eur == 0.0 and (not sp_m_eur or (sp_m_eur.get("line") is None and not sp_m_eur.get("line_label"))):
            for lf in ("line_spread_dk", "close_spread_pk", "close"):
                lv = raw.get(lf) if (isinstance(raw, dict) and raw.get(lf) is not None) else row.get(lf)
                if lv is not None:
                    try:
                        sp_line_eur = float(lv)
                        break
                    except (ValueError, TypeError):
                        pass

        def _eur_split(tk_pp, ck_pp, tk_dk, ck_dk, m_obj):
            for tk, ck in ((tk_pp, ck_pp), (tk_dk, ck_dk)):
                tv = raw.get(tk) if (isinstance(raw, dict) and raw.get(tk) is not None) else row.get(tk)
                cv = raw.get(ck) if (isinstance(raw, dict) and raw.get(ck) is not None) else row.get(ck)
                if tv is not None and cv is not None:
                    try:
                        tf, cf = float(tv), float(cv)
                        if tf > 0.0 or cf > 0.0:
                            return tf, cf, (tf - cf)
                    except (ValueError, TypeError):
                        pass
            if m_obj:
                for s in m_obj.get("sources", []):
                    st, sc = s.get("tickets"), s.get("cash")
                    if st is not None and sc is not None:
                        try:
                            tf, cf = float(st), float(sc)
                            if tf > 0.0 or cf > 0.0:
                                return tf, cf, (tf - cf)
                        except (ValueError, TypeError):
                            pass
            return None, None, None

        t_sp_a, c_sp_a, sp_gap_h = _eur_split("tickets_pp", "cash_pp", "tickets_dk", "cash_dk", sp_m_eur)
        t_ml_a, c_ml_a, ml_gap_h = _eur_split("tickets_pp_ml", "cash_pp_ml", "tickets_dk_ml", "cash_dk_ml", ml_m_eur)

        eur_leaf_id = None
        eur_leaf_type = ""
        eur_leaf_title = ""
        eur_leaf_badge = ""
        eur_badge_text = ""
        eur_rec_pick = None

        # Leaf 1: Road Dog Sharp ML Cash (48-28 ATS, 63.2% Win, +20.6% ROI)
        if sp_line_eur < 0.0 and ml_gap_h is not None and ml_gap_h <= -20.0:
            eur_leaf_id = "EUR_RoadDog_MLCash"
            eur_leaf_type = "steam"
            eur_leaf_title = "EuroLeague Road Dog Sharp ML Cash"
            eur_leaf_badge = "🌳 🏀 EUR Road Dog ML Cash"
            eur_badge_text = "🌳 🏀 EUR Road Dog ML Cash (63% Win, +21% ROI)"
            eur_rec_pick = "away"
        # Leaf 2: Home Dog Sharp Spread Cash (39-21 ATS, 65.0% Win, +24.1% ROI)
        elif sp_line_eur > 0.0 and sp_gap_h is not None and sp_gap_h >= 5.0:
            eur_leaf_id = "EUR_HomeDog_SpCash"
            eur_leaf_type = "steam"
            eur_leaf_title = "EuroLeague Home Dog Sharp Spread Cash"
            eur_leaf_badge = "🌳 🏀 EUR Home Dog Spread Cash"
            eur_badge_text = "🌳 🏀 EUR Home Dog Spread Cash (65% Win, +24% ROI)"
            eur_rec_pick = "home"
        # Leaf 3: Home Dog Public Fade ML (21-15 ATS, 58.3% Win, +11.4% ROI)
        elif sp_line_eur > 0.0 and t_ml_a is not None and t_ml_a >= 75.0 and ml_gap_h is not None and ml_gap_h >= 3.0:
            eur_leaf_id = "EUR_HomeDog_PublicFadeML"
            eur_leaf_type = "fade"
            eur_leaf_title = "EuroLeague Home Dog Public Fade ML"
            eur_leaf_badge = "🌳 🏀 EUR Home Dog Public Fade"
            eur_badge_text = "🌳 🏀 EUR Home Dog Public Fade (58% Win, +11% ROI)"
            eur_rec_pick = "home"
        # Leaf 4: Home Favorite Dual Spread + ML Sharp Cash (60.0% Win, +14.5% ROI)
        elif sp_line_eur < 0.0 and sp_gap_h is not None and sp_gap_h >= 20.0 and ml_gap_h is not None and ml_gap_h >= 12.0:
            eur_leaf_id = "EUR_HomeFav_DualSharp"
            eur_leaf_type = "steam"
            eur_leaf_title = "EuroLeague Home Fav Dual Sharp Cash"
            eur_leaf_badge = "🌳 🏀 EUR Home Fav Dual Sharp"
            eur_badge_text = "🌳 🏀 EUR Home Fav Dual Sharp (60% Win, +15% ROI)"
            eur_rec_pick = "home"

        if eur_leaf_id is not None and eur_rec_pick is not None:
            win_sp_eur = sp_m_eur.get("winning_side") if sp_m_eur else None
            eur_outcome = None
            if win_sp_eur:
                eur_outcome = "win" if (eur_rec_pick == win_sp_eur) else ("push" if win_sp_eur == "push" else "loss")
            qualifying_plays.append({
                "market_key": "spread",
                "chosen_type": "decision_tree",
                "leaf_id": eur_leaf_id,
                "leaf_type": eur_leaf_type,
                "leaf_title": eur_leaf_title,
                "leaf_badge": eur_leaf_badge,
                "recommended_pick": eur_rec_pick,
                "badge_text": eur_badge_text,
                "outcome": eur_outcome,
                "is_euro_dt": True,
            })

    # 🏀 NBA PRESEASON DECISION TREE RULES ("Gap 10+ with line movement of 2%+ the same way" - 23-10 record)
    if is_nba_pre:
        nba_pre_specs = [
            ("spread", "tickets_pk", "cash_pk", "lm_spread_change_pk", ("home", "away")),
            ("moneyline", "tickets_pk_ml", "cash_pk_ml", "lm_ml_change_pk", ("home", "away")),
            ("total", "tickets_pk_t", "cash_pk_t", "lm_total_change_pk", ("over", "under")),
        ]
        for m_key, tk, ck, lk, (pos_pick, neg_pick) in nba_pre_specs:
            t_val = raw.get(tk) if (isinstance(raw, dict) and raw.get(tk) is not None) else row.get(tk)
            c_val = raw.get(ck) if (isinstance(raw, dict) and raw.get(ck) is not None) else row.get(ck)
            lm_val = raw.get(lk) if (isinstance(raw, dict) and raw.get(lk) is not None) else row.get(lk)
            if t_val is None or c_val is None or lm_val is None:
                continue
            try:
                t = float(t_val)
                c = float(c_val)
                lm = float(lm_val)
            except (ValueError, TypeError):
                continue

            g = c - t
            if abs(g) >= 10.0 and abs(lm) >= 2.0 and (lm > 0) == (g > 0):
                rec_pick = pos_pick if g > 0 else neg_pick
                m = next((x for x in markets if x.get("key") == m_key), None)
                win_side = m.get("winning_side") if m else None
                outcome = None
                if win_side:
                    outcome = "win" if (rec_pick == win_side) else ("push" if win_side == "push" else "loss")

                qualifying_plays.append({
                    "market_key": m_key,
                    "chosen_type": "decision_tree",
                    "leaf_id": "NbaPreseasonGapLM",
                    "leaf_type": "steam",
                    "leaf_title": "NBA Preseason Gap + LM",
                    "leaf_badge": "🌳 🏀 Preseason Gap+LM",
                    "recommended_pick": rec_pick,
                    "badge_text": "🌳 🏀 Preseason Gap+LM (23-10)",
                    "outcome": outcome,
                    "is_nba_pre_dt": True,
                })

    # 🌳 MULTI-SPORT DECISION TREE LEAVES (Sharp Steam, Public Fade)
    sp_m = next((m for m in markets if m.get("key") == "spread"), None)
    ml_m = next((m for m in markets if m.get("key") == "moneyline"), None)

    sp_gap = float(sp_m.get("combined_gap") or 0.0) if sp_m else 0.0
    ml_gap = float(ml_m.get("combined_gap") or 0.0) if ml_m else 0.0

    side_gaps = [g for g in [sp_gap, ml_gap] if g != 0.0]
    combined_side_gap = abs(sum(side_gaps)) if side_gaps else 0.0

    for m in markets:
        m_key = m.get("key")
        gap = m.get("combined_gap")
        sharp = m.get("sharp_pick")
        win_side = m.get("winning_side")
        sources = m.get("sources", [])
        src_cnt = len(sources)

        if gap is None or not sharp or src_cnt < min_sources:
            continue
        if is_cbb:
            # CBB uses its dedicated Hot-Pocket & PlayerProps Decision Tree leaves below
            # rather than generic multi-sport public_fade (which fires on +30 buy-game blowouts).
            continue

        abs_gap = abs(float(gap))
        valid_tickets = [s["tickets"] for s in sources if s.get("tickets") is not None]
        avg_tix_away_or_over = sum(valid_tickets) / len(valid_tickets) if valid_tickets else 50.0

        if m_key == "total":
            sharp_tickets = avg_tix_away_or_over if sharp == "over" else (100.0 - avg_tix_away_or_over)
        else:
            sharp_tickets = avg_tix_away_or_over if sharp == "away" else (100.0 - avg_tix_away_or_over)

        # Sharp Steam: Tickets >= 70.87% or Public Fade: Tickets <= 59.31%
        if combined_side_gap >= 95.78 and abs_gap >= 32.0:
            badge_text = ""
            leaf_type = ""
            leaf_id = None
            leaf_title = ""
            leaf_badge = ""
            if sharp_tickets >= 70.87:
                leaf_id = "sharp_steam"
                leaf_type = "steam"
                leaf_title = "Sharp Steam"
                leaf_badge = "🌳 🍃 Sharp Steam"
                badge_text = "🌳 🍃 Sharp Steam (87% Win)"
            elif sharp_tickets <= 59.31:
                leaf_id = "public_fade"
                leaf_type = "fade"
                leaf_title = "Public Fade"
                leaf_badge = "🌳 🍃 Public Fade"
                badge_text = "🌳 🍃 Public Fade (89% Win)"
            else:
                continue

            outcome = None
            if win_side:
                outcome = "win" if (sharp == win_side) else "loss"

            qualifying_plays.append({
                "market_key": m_key,
                "chosen_type": "decision_tree",
                "leaf_id": leaf_id,
                "leaf_type": leaf_type,
                "leaf_title": leaf_title,
                "leaf_badge": leaf_badge,
                "recommended_pick": sharp,
                "badge_text": badge_text,
                "outcome": outcome,
            })

    # 🎯 PLAYERPROPS MULTI-BOOK DECISION TREE RULES (Point Spreads & Over/Under Totals)
    if volume >= 30000.0 and not is_nba_pre and not is_tennis and not is_soccer:
        def _get_away_or_over_split(m_obj, raw_tk, raw_ck, src_keys, invert_raw=False):
            t_v = raw.get(raw_tk) if (isinstance(raw, dict) and raw.get(raw_tk) is not None) else row.get(raw_tk)
            c_v = raw.get(raw_ck) if (isinstance(raw, dict) and raw.get(raw_ck) is not None) else row.get(raw_ck)
            if t_v is not None and c_v is not None:
                try:
                    tf = float(t_v)
                    cf = float(c_v)
                    if invert_raw:
                        tf = 100.0 - tf
                        cf = 100.0 - cf
                    return (tf, cf)
                except (ValueError, TypeError):
                    pass
            if m_obj:
                for s in m_obj.get("sources", []):
                    if s.get("key") in src_keys or s.get("label") in src_keys:
                        st = s.get("tickets")
                        sc = s.get("cash")
                        if st is not None and sc is not None:
                            try:
                                return (float(st), float(sc))
                            except (ValueError, TypeError):
                                pass
            return (None, None)

        # --- A. Point Spread PlayerProps Leaves (S1 - S7) ---
        if sp_m:
            pp_a = _get_away_or_over_split(sp_m, "tickets_pp", "cash_pp", ("pp", "PlayerProps", "Recreational Public Book 2", "Retail Sportsbook 2"), invert_raw=False)
            if pp_a[0] is not None and pp_a[1] is not None:
                pk_a = _get_away_or_over_split(sp_m, "tickets_pk", "cash_pk", ("pk", "pikkit", "Pikkit", "Public Syndicate Data"), invert_raw=True)
                dk_a = _get_away_or_over_split(sp_m, "tickets_dk", "cash_dk", ("dk", "draftkings", "DK", "DraftKings", "Public Book 1"), invert_raw=False)
                ci_a = _get_away_or_over_split(sp_m, "tickets_circa", "cash_circa", ("circa", "Circa", "Sharp Book 1"), invert_raw=False)
                sb_a = _get_away_or_over_split(sp_m, "tickets_sbd", "cash_sbd", ("sbd", "SBD", "Small Stakes Book 1"), invert_raw=False)

                valid_sp_books = sum(1 for b in (pp_a, pk_a, dk_a, ci_a, sb_a) if b[0] is not None and b[1] is not None)
                if valid_sp_books >= min_sources:
                    sp_line_val = parse_market_line_number(sp_m)
                    if sp_line_val == 0.0 and sp_m.get("line") is None and not sp_m.get("line_label"):
                        for lf in ("close_spread_pk", "line_spread_dk", "close"):
                            lv = raw.get(lf) if (isinstance(raw, dict) and raw.get(lf) is not None) else row.get(lf)
                            if lv is not None:
                                try:
                                    sp_line_val = float(lv)
                                    break
                                except (ValueError, TypeError):
                                    pass

                    lm_sp_val = raw.get("lm_spread_change_pk") if (isinstance(raw, dict) and raw.get("lm_spread_change_pk") is not None) else row.get("lm_spread_change_pk")
                    try:
                        lm_sp = float(lm_sp_val) if lm_sp_val is not None else 0.0
                    except (ValueError, TypeError):
                        lm_sp = 0.0

                    win_sp_side = sp_m.get("winning_side")
                    sp_matched = False

                    for side in ("away", "home"):
                        if sp_matched:
                            break

                        def _side_vals(b_tuple, s_dir=side):
                            if b_tuple[0] is None or b_tuple[1] is None:
                                return (None, None, None)
                            t_s = b_tuple[0] if s_dir == "away" else (100.0 - b_tuple[0])
                            c_s = b_tuple[1] if s_dir == "away" else (100.0 - b_tuple[1])
                            return (t_s, c_s, c_s - t_s)

                        pp_tix, pp_cash, pp_gap = _side_vals(pp_a)
                        pk_tix, pk_cash, pk_gap = _side_vals(pk_a)
                        dk_tix, dk_cash, dk_gap = _side_vals(dk_a)
                        ci_tix, ci_cash, ci_gap = _side_vals(ci_a)
                        sb_tix, sb_cash, sb_gap = _side_vals(sb_a)

                        other_gaps = [g for g in (pk_gap, dk_gap, ci_gap, sb_gap) if g is not None]
                        other_sum_gap = sum(other_gaps)
                        all_gaps = [g for g in (pp_gap, pk_gap, dk_gap, ci_gap, sb_gap) if g is not None]
                        books_pos = sum(1 for g in all_gaps if g > 0)
                        books_gap10 = sum(1 for g in all_gaps if g >= 10.0)

                        side_line = (-sp_line_val) if side == "away" else sp_line_val
                        side_lm = (-lm_sp) if side == "away" else lm_sp
                        raw_top10_sp = raw.get("top10_covers") if (isinstance(raw, dict) and raw.get("top10_covers") is not None) else row.get("top10_covers")
                        try:
                            top10_sp_away = float(raw_top10_sp) if raw_top10_sp is not None else None
                        except (ValueError, TypeError):
                            top10_sp_away = None
                        side_top10_sp = (top10_sp_away if side == "away" else (100.0 - top10_sp_away)) if top10_sp_away is not None else None

                        sp_leaf_id = None
                        sp_leaf_type = ""
                        sp_leaf_title = ""
                        sp_leaf_badge = ""
                        sp_badge_text = ""

                        # S6: CBB Pikkit vs PlayerProps Competitive Underdog + Covers Top 10% Fade (48-21 ATS, 69.6% Win, +32.8% ROI — W1 69.2%, W2 69.6%)
                        if (
                            sport_code in ("CBB", "NCAAB")
                            and pk_cash is not None
                            and (pk_cash - pp_cash) >= 15.0
                            and 0.0 < side_line <= 12.0
                            and (dk_gap is None or dk_gap >= 0.0)
                            and (side_top10_sp is None or side_top10_sp <= 50.0)
                        ):
                            sp_leaf_id = "PP_CBB_PKvsPPDog"
                            sp_leaf_type = "fade"
                            sp_leaf_title = "CBB Pikkit vs PP & Covers Top 10% Underdog (<=+12)"
                            sp_leaf_badge = "🌳 🎯 CBB PK>PP+Top10 Dog"
                            sp_badge_text = "🌳 🎯 CBB PK>PP+Top10 Dog (70% Win, +33% ROI)"
                        # S1: NBA Pikkit Cash vs PlayerProps Tickets (68.9% Win, +31.4% ROI — Symmetrized: Away 72.7%, Home 66.7%)
                        elif sport_code == "NBA" and pk_cash is not None and (pk_cash - pp_tix) >= 15.0 and books_gap10 >= 2:
                            sp_leaf_id = "PP_NBA_SharpVsRetail"
                            sp_leaf_type = "fade"
                            sp_leaf_title = "NBA Pikkit Cash vs PlayerProps Tickets"
                            sp_leaf_badge = "🌳 🎯 NBA PK vs PP Public"
                            sp_badge_text = "🌳 🎯 NBA PK vs PP Public (69% Win, +31% ROI)"
                        # S2: NBA PlayerProps + Pikkit Sharp (66.0% Win, +25.9% ROI — Symmetrized: Away 60.0%, Home 67.6%)
                        elif sport_code == "NBA" and pk_gap is not None and pp_gap >= 10.0 and pk_gap >= 5.0 and books_pos >= 3:
                            sp_leaf_id = "PP_NBA_DualSharp"
                            sp_leaf_type = "steam"
                            sp_leaf_title = "NBA PlayerProps + Pikkit Sharp"
                            sp_leaf_badge = "🌳 🎯 NBA PP+PK Sharp"
                            sp_badge_text = "🌳 🎯 NBA PP+PK Sharp (66% Win, +26% ROI)"
                        # S3: PlayerProps Public Fade + Steam (64.1% Win, +22.4% ROI — Symmetrized: Away 67.6%, Home 61.0%)
                        elif sport_code in ("NBA", "CFB", "WNBA", "NFL") and pp_tix <= 35.0 and side_lm >= 2.0 and other_sum_gap >= 15.0:
                            sp_leaf_id = "PP_Spread_FadeSteam"
                            sp_leaf_type = "fade"
                            sp_leaf_title = "PlayerProps Public Fade + Steam"
                            sp_leaf_badge = "🌳 🎯 PP Fade + Steam"
                            sp_badge_text = "🌳 🎯 PP Fade + Steam (64% Win, +22% ROI)"
                        # S4: PlayerProps Fade + DK Sharp (63.4% Win, +21.1% ROI — Symmetrized: Away 63.3%, Home 63.6%)
                        elif sport_code in ("NBA", "CFB", "WNBA", "NFL") and dk_gap is not None and pp_tix <= 35.0 and dk_gap >= 10.0 and side_lm >= -0.1:
                            sp_leaf_id = "PP_Spread_DKConfirm"
                            sp_leaf_type = "fade"
                            sp_leaf_title = "PlayerProps Fade + DK Sharp"
                            sp_leaf_badge = "🌳 🎯 PP Fade + DK Sharp"
                            sp_badge_text = "🌳 🎯 PP Fade + DK Sharp (63% Win, +21% ROI)"

                        if sp_leaf_id is not None:
                            outcome = None
                            if win_sp_side:
                                outcome = "win" if (side == win_sp_side) else ("push" if win_sp_side == "push" else "loss")
                            qualifying_plays.append({
                                "market_key": "spread",
                                "chosen_type": "decision_tree",
                                "leaf_id": sp_leaf_id,
                                "leaf_type": sp_leaf_type,
                                "leaf_title": sp_leaf_title,
                                "leaf_badge": sp_leaf_badge,
                                "recommended_pick": side,
                                "badge_text": sp_badge_text,
                                "outcome": outcome,
                                "is_pp_dt": True,
                            })
                            sp_matched = True

        # --- B. Over / Under Total PlayerProps Leaves (T1 - T9) ---
        tot_m = next((m for m in markets if m.get("key") == "total"), None)
        if tot_m:
            pp_o = _get_away_or_over_split(tot_m, "tickets_pp_t", "cash_pp_t", ("pp", "PlayerProps", "Recreational Public Book 2", "Retail Sportsbook 2"), invert_raw=False)
            if pp_o[0] is not None and pp_o[1] is not None:
                pk_o = _get_away_or_over_split(tot_m, "tickets_pk_t", "cash_pk_t", ("pk", "pikkit", "Pikkit", "Public Syndicate Data"), invert_raw=False)
                dk_o = _get_away_or_over_split(tot_m, "tickets_dk_t", "cash_dk_t", ("dk", "draftkings", "DK", "DraftKings", "Public Book 1"), invert_raw=False)
                ci_o = _get_away_or_over_split(tot_m, "tickets_circa_t", "cash_circa_t", ("circa", "Circa", "Sharp Book 1"), invert_raw=False)
                sb_o = _get_away_or_over_split(tot_m, "tickets_sbd_t", "cash_sbd_t", ("sbd", "SBD", "Small Stakes Book 1"), invert_raw=False)

                valid_tot_books = sum(1 for b in (pp_o, pk_o, dk_o, ci_o, sb_o) if b[0] is not None and b[1] is not None)
                if valid_tot_books >= min_sources:
                    lm_tot_val = raw.get("lm_total_change_pk") if (isinstance(raw, dict) and raw.get("lm_total_change_pk") is not None) else row.get("lm_total_change_pk")
                    try:
                        lm_tot = float(lm_tot_val) if lm_tot_val is not None else 0.0
                    except (ValueError, TypeError):
                        lm_tot = 0.0

                    win_tot_side = tot_m.get("winning_side")
                    tot_matched = False

                    for side in ("over", "under"):
                        if tot_matched:
                            break

                        def _tot_side_vals(b_tuple, s_dir=side):
                            if b_tuple[0] is None or b_tuple[1] is None:
                                return (None, None, None)
                            t_s = b_tuple[0] if s_dir == "over" else (100.0 - b_tuple[0])
                            c_s = b_tuple[1] if s_dir == "over" else (100.0 - b_tuple[1])
                            return (t_s, c_s, c_s - t_s)

                        pp_tix, pp_cash, pp_gap = _tot_side_vals(pp_o)
                        pk_tix, pk_cash, pk_gap = _tot_side_vals(pk_o)
                        dk_tix, dk_cash, dk_gap = _tot_side_vals(dk_o)
                        ci_tix, ci_cash, ci_gap = _tot_side_vals(ci_o)
                        sb_tix, sb_cash, sb_gap = _tot_side_vals(sb_o)

                        other_gaps = [g for g in (pk_gap, dk_gap, ci_gap, sb_gap) if g is not None]
                        other_sum_gap = sum(other_gaps)
                        all_gaps = [g for g in (pp_gap, pk_gap, dk_gap, ci_gap, sb_gap) if g is not None]
                        books_pos = sum(1 for g in all_gaps if g > 0)
                        books_gap10 = sum(1 for g in all_gaps if g >= 10.0)

                        side_lm = lm_tot if side == "over" else (-lm_tot)

                        tot_leaf_id = None
                        tot_leaf_type = ""
                        tot_leaf_title = ""
                        tot_leaf_badge = ""
                        tot_badge_text = ""

                        # T2: NBA PlayerProps + Pikkit Sharp Total (71.4% Win, +36.4% ROI — Symmetrized: Over 75.0%, Under 55.6%)
                        if sport_code == "NBA" and pk_gap is not None and pp_cash >= 60.0 and pk_gap >= 5.0 and books_gap10 >= 2:
                            tot_leaf_id = "PP_NBA_Tot_SharpCons"
                            tot_leaf_type = "steam"
                            tot_leaf_title = "NBA PlayerProps + Pikkit Sharp Total"
                            tot_leaf_badge = "🌳 🎯 NBA PP+PK Total"
                            tot_badge_text = "🌳 🎯 NBA PP+PK Total (71% Win, +36% ROI)"
                        # T8: PlayerProps Cash + Steam Total (68.2% Win, +30.2% ROI — Symmetrized: Over 66.7%, Under 69.8%)
                        elif sb_gap is not None and pp_cash >= 60.0 and sb_gap >= 10.0 and side_lm >= 2.0:
                            tot_leaf_id = "PP_Tot_CashSteam"
                            tot_leaf_type = "steam"
                            tot_leaf_title = "PlayerProps Cash + Steam Total"
                            tot_leaf_badge = "🌳 🎯 PP Cash + Steam Total"
                            tot_badge_text = "🌳 🎯 PP Cash + Steam Total (68% Win, +30% ROI)"
                        # T5: CFB PlayerProps + DK + SBD Total (67.6% Win, +29.1% ROI — Symmetrized: Over 63.8%, Under 90.0%)
                        elif sport_code == "CFB" and dk_gap is not None and sb_gap is not None and pp_cash >= 65.0 and dk_gap >= 5.0 and sb_gap >= 10.0:
                            tot_leaf_id = "PP_CFB_Tot_TripleSharp"
                            tot_leaf_type = "steam"
                            tot_leaf_title = "CFB PlayerProps + DK + SBD Total"
                            tot_leaf_badge = "🌳 🎯 CFB PP+DK+SBD Total"
                            tot_badge_text = "🌳 🎯 CFB PP+DK+SBD Total (68% Win, +29% ROI)"
                        # T3: MLB PlayerProps Cash vs DK Total (61.0% Win, +16.4% ROI — Symmetrized: Over 57.5%, Under 66.0%)
                        elif sport_code == "MLB" and dk_cash is not None and (pp_cash - dk_cash) >= 15.0 and books_pos >= 3 and volume >= 30000.0:
                            tot_leaf_id = "PP_MLB_Tot_PPvsDK"
                            tot_leaf_type = "fade"
                            tot_leaf_title = "MLB PlayerProps Cash vs DK Total"
                            tot_leaf_badge = "🌳 🎯 MLB PP>DK Total"
                            tot_badge_text = "🌳 🎯 MLB PP>DK Total (61% Win, +16% ROI)"

                        if tot_leaf_id is not None:
                            outcome = None
                            if win_tot_side:
                                outcome = "win" if (side == win_tot_side) else ("push" if win_tot_side == "push" else "loss")
                            qualifying_plays.append({
                                "market_key": "total",
                                "chosen_type": "decision_tree",
                                "leaf_id": tot_leaf_id,
                                "leaf_type": tot_leaf_type,
                                "leaf_title": tot_leaf_title,
                                "leaf_badge": tot_leaf_badge,
                                "recommended_pick": side,
                                "badge_text": tot_badge_text,
                                "outcome": outcome,
                                "is_pp_dt": True,
                            })
                            tot_matched = True

    # 🏀 COLLEGE BASKETBALL (CBB) HOT-POCKET DECISION TREE RULES (Spreads & Totals)
    if sport_code in ("CBB", "NCAAB"):
        def _cbb_away_or_over_split(m_obj, raw_tk, raw_ck, src_keys, invert_raw=False):
            t_v = raw.get(raw_tk) if (isinstance(raw, dict) and raw.get(raw_tk) is not None) else row.get(raw_tk)
            c_v = raw.get(raw_ck) if (isinstance(raw, dict) and raw.get(raw_ck) is not None) else row.get(raw_ck)
            if t_v is not None and c_v is not None:
                try:
                    tf = float(t_v)
                    cf = float(c_v)
                    if raw_tk in ("tickets_dk", "tickets_dk_t") and tf == 0.0 and cf == 0.0:
                        pass
                    else:
                        if invert_raw:
                            tf = 100.0 - tf
                            cf = 100.0 - cf
                        return (tf, cf)
                except (ValueError, TypeError):
                    pass
            if m_obj:
                for s in m_obj.get("sources", []):
                    if s.get("key") in src_keys or s.get("label") in src_keys:
                        st = s.get("tickets")
                        sc = s.get("cash")
                        if st is not None and sc is not None:
                            try:
                                return (float(st), float(sc))
                            except (ValueError, TypeError):
                                pass
            return (None, None)

        # --- A. CBB Point Spread Hot-Pocket Leaves ---
        if sp_m and not any(p.get("market_key") == "spread" for p in qualifying_plays):
            dk_a = _cbb_away_or_over_split(sp_m, "tickets_dk", "cash_dk", ("dk", "draftkings", "DK", "DraftKings", "Public Book 1"), invert_raw=False)
            pk_a = _cbb_away_or_over_split(sp_m, "tickets_pk", "cash_pk", ("pk", "pikkit", "Pikkit", "Public Syndicate Data"), invert_raw=True)
            pp_a = _cbb_away_or_over_split(sp_m, "tickets_pp", "cash_pp", ("pp", "PlayerProps", "Recreational Public Book 2", "Retail Sportsbook 2"), invert_raw=False)
            ci_a = _cbb_away_or_over_split(sp_m, "tickets_circa", "cash_circa", ("circa", "Circa", "Sharp Book 1"), invert_raw=False)
            sb_a = _cbb_away_or_over_split(sp_m, "tickets_sbd", "cash_sbd", ("sbd", "SBD", "Small Stakes Book 1"), invert_raw=False)

            valid_cbb_sp_books = sum(1 for b in (dk_a, pk_a, pp_a, ci_a, sb_a) if b[0] is not None and b[1] is not None)
            if valid_cbb_sp_books >= min_sources:
                sp_line_val = parse_market_line_number(sp_m)
                if sp_line_val == 0.0 and sp_m.get("line") is None and not sp_m.get("line_label"):
                    for lf in ("close_spread_pk", "line_spread_dk", "close"):
                        lv = raw.get(lf) if (isinstance(raw, dict) and raw.get(lf) is not None) else row.get(lf)
                        if lv is not None:
                            try:
                                sp_line_val = float(lv)
                                break
                            except (ValueError, TypeError):
                                pass

                win_sp_side = sp_m.get("winning_side")
                cbb_sp_matched = False

                for side in ("away", "home"):
                    if cbb_sp_matched:
                        break

                    def _cbb_side_vals(b_tuple, s_dir=side):
                        if b_tuple[0] is None or b_tuple[1] is None:
                            return (None, None, None)
                        t_s = b_tuple[0] if s_dir == "away" else (100.0 - b_tuple[0])
                        c_s = b_tuple[1] if s_dir == "away" else (100.0 - b_tuple[1])
                        return (t_s, c_s, c_s - t_s)

                    dk_tix, dk_cash, dk_gap = _cbb_side_vals(dk_a)
                    pk_tix, pk_cash, pk_gap = _cbb_side_vals(pk_a)
                    pp_tix, pp_cash, pp_gap = _cbb_side_vals(pp_a)
                    ci_tix, ci_cash, ci_gap = _cbb_side_vals(ci_a)
                    sb_tix, sb_cash, sb_gap = _cbb_side_vals(sb_a)

                    all_gaps = [g for g in (dk_gap, pk_gap, pp_gap, ci_gap, sb_gap) if g is not None]
                    all_tix = [t for t in (dk_tix, pk_tix, pp_tix, ci_tix, sb_tix) if t is not None]
                    avg_side_tix = (sum(all_tix) / len(all_tix)) if all_tix else 50.0
                    books_pos = sum(1 for g in all_gaps if g > 0)

                    side_line = (-sp_line_val) if side == "away" else sp_line_val
                    # ml_gap is Home-oriented (>0 Home, <0 Away)
                    side_ml_gap = (-ml_gap) if side == "away" else ml_gap

                    # Covers Normal (tickets_covers) & Covers Top 10% Users (top10_covers) — both stored as Away %
                    raw_cov_sp = raw.get("tickets_covers") if (isinstance(raw, dict) and raw.get("tickets_covers") is not None) else row.get("tickets_covers")
                    raw_top10_sp = raw.get("top10_covers") if (isinstance(raw, dict) and raw.get("top10_covers") is not None) else row.get("top10_covers")
                    try:
                        cov_sp_away = float(raw_cov_sp) if raw_cov_sp is not None else None
                    except (ValueError, TypeError):
                        cov_sp_away = None
                    try:
                        top10_sp_away = float(raw_top10_sp) if raw_top10_sp is not None else None
                    except (ValueError, TypeError):
                        top10_sp_away = None
                    cov_side = (cov_sp_away if side == "away" else (100.0 - cov_sp_away)) if cov_sp_away is not None else None
                    top10_side = (top10_sp_away if side == "away" else (100.0 - top10_sp_away)) if top10_sp_away is not None else None

                    cbb_leaf_id = None
                    cbb_leaf_type = ""
                    cbb_leaf_title = ""
                    cbb_leaf_badge = ""
                    cbb_badge_text = ""

                    # 1. CBB Covers Public + Top 10% Double Fade + SBD Sharp (67-25 ATS / 72.8% Win, +39.0% ROI — W1 71.9%, W2 75.0%)
                    if cov_side is not None and top10_side is not None and cov_side <= 49.0 and top10_side <= 39.0 and sb_gap is not None and sb_gap >= 2.0 and abs(side_line) <= 18.0:
                        cbb_leaf_id = "CBB_Covers_Top10_DoubleFade"
                        cbb_leaf_type = "fade"
                        cbb_leaf_title = "CBB Covers Public & Top 10% Double Fade + SBD"
                        cbb_leaf_badge = "🌳 🏀 CBB Covers+Top10 Fade"
                        cbb_badge_text = "🌳 🏀 CBB Covers+Top10 Fade (73% Win, +39% ROI)"
                    # 2. CBB DraftKings + Pikkit Dual-Sharp + Covers Top 10% Signal (89-51 all-time, 67.0% Nov-Dec, 49-20 / 71.0% Nov 2026)
                    elif dk_gap is not None and pk_gap is not None and abs(side_line) <= 18.0 and dk_gap >= 10.0 and pk_gap >= 5.0 and (top10_side is None or abs(top10_side - 50.0) >= 8.0):
                        cbb_leaf_id = "CBB_DK_PK_DualSharp"
                        cbb_leaf_type = "steam"
                        cbb_leaf_title = "CBB DK + Pikkit Dual Sharp Spread"
                        cbb_leaf_badge = "🌳 🏀 CBB DK+PK Sharp"
                        cbb_badge_text = "🌳 🏀 CBB DK+PK Sharp (71% Win, +36% ROI)"
                    # 3. CBB Moneyline Sharp Spillover to Spread + Covers Public Fade (208-151 all-time, 62.6% Nov-Dec, 49-23 / 68.1% Nov 2026 — W1 68.0%, W2 68.2%)
                    elif (
                        dk_gap is not None
                        and dk_gap >= 10.0
                        and side_ml_gap >= 15.0
                        and (ci_gap is None or ci_gap <= 18.0)
                        and abs(side_line) <= 18.0
                        and (cov_side is None or cov_side <= 48.0)
                    ):
                        cbb_leaf_id = "CBB_MLSpillover_Spread"
                        cbb_leaf_type = "steam"
                        cbb_leaf_title = "CBB Moneyline Sharp Spillover + Covers Public Fade"
                        cbb_leaf_badge = "🌳 🏀 CBB ML→Spread"
                        cbb_badge_text = "🌳 🏀 CBB ML→Spread (68% Win, +30% ROI)"
                    # 4. CBB Covers Public Fade + SBD Sharp Handle (53-29 ATS / 64.6% Win, +23.4% ROI — W1 64.0%, W2 65.6%)
                    elif cov_side is not None and cov_side <= 49.0 and sb_gap is not None and sb_gap >= 12.0 and (dk_gap is None or dk_gap >= 0.0) and abs(side_line) <= 18.0:
                        cbb_leaf_id = "CBB_Covers_PublicFade_SBD"
                        cbb_leaf_type = "fade"
                        cbb_leaf_title = "CBB Covers Public Fade + SBD Sharp"
                        cbb_leaf_badge = "🌳 🏀 CBB Covers Fade+SBD"
                        cbb_badge_text = "🌳 🏀 CBB Covers Fade+SBD (65% Win, +23% ROI)"
                    # 5. CBB Competitive Underdog PK vs PP + Covers Top 10% Fade (48-21 ATS / 69.6% Win, +32.8% ROI — W1 69.2%, W2 69.6%)
                    elif (
                        0.0 < side_line <= 12.0
                        and pk_cash is not None
                        and pp_cash is not None
                        and (pk_cash - pp_cash) >= 15.0
                        and (dk_gap is None or dk_gap >= 0.0)
                        and (top10_side is None or top10_side <= 50.0)
                    ):
                        cbb_leaf_id = "CBB_CompetitiveDog_Sharp"
                        cbb_leaf_type = "fade"
                        cbb_leaf_title = "CBB Competitive Underdog PK>PP + Top 10% Fade (<=+12)"
                        cbb_leaf_badge = "🌳 🏀 CBB Short Dog Sharp"
                        cbb_badge_text = "🌳 🏀 CBB Short Dog Sharp (70% Win, +33% ROI)"

                    if cbb_leaf_id is not None:
                        outcome = None
                        if win_sp_side:
                            outcome = "win" if (side == win_sp_side) else ("push" if win_sp_side == "push" else "loss")
                        qualifying_plays.append({
                            "market_key": "spread",
                            "chosen_type": "decision_tree",
                            "leaf_id": cbb_leaf_id,
                            "leaf_type": cbb_leaf_type,
                            "leaf_title": cbb_leaf_title,
                            "leaf_badge": cbb_leaf_badge,
                            "recommended_pick": side,
                            "badge_text": cbb_badge_text,
                            "outcome": outcome,
                            "is_cbb_dt": True,
                        })
                        cbb_sp_matched = True

        # --- B. CBB Over / Under Total Hot-Pocket Leaves ---
        tot_m_cbb = next((m for m in markets if m.get("key") == "total"), None)
        if tot_m_cbb and not any(p.get("market_key") == "total" for p in qualifying_plays):
            dk_o = _cbb_away_or_over_split(tot_m_cbb, "tickets_dk_t", "cash_dk_t", ("dk", "draftkings", "DK", "DraftKings", "Public Book 1"), invert_raw=False)
            pk_o = _cbb_away_or_over_split(tot_m_cbb, "tickets_pk_t", "cash_pk_t", ("pk", "pikkit", "Pikkit", "Public Syndicate Data"), invert_raw=False)
            pp_o = _cbb_away_or_over_split(tot_m_cbb, "tickets_pp_t", "cash_pp_t", ("pp", "PlayerProps", "Recreational Public Book 2", "Retail Sportsbook 2"), invert_raw=False)
            ci_o = _cbb_away_or_over_split(tot_m_cbb, "tickets_circa_t", "cash_circa_t", ("circa", "Circa", "Sharp Book 1"), invert_raw=False)
            sb_o = _cbb_away_or_over_split(tot_m_cbb, "tickets_sbd_t", "cash_sbd_t", ("sbd", "SBD", "Small Stakes Book 1"), invert_raw=False)

            valid_cbb_tot_books = sum(1 for b in (dk_o, pk_o, pp_o, ci_o, sb_o) if b[0] is not None and b[1] is not None)
            if valid_cbb_tot_books >= min_sources:
                tot_line_val = parse_market_line_number(tot_m_cbb)
                if tot_line_val == 0.0 and tot_m_cbb.get("line") is None and not tot_m_cbb.get("line_label"):
                    for lf in ("close_total_pk", "line_total_dk", "total"):
                        lv = raw.get(lf) if (isinstance(raw, dict) and raw.get(lf) is not None) else row.get(lf)
                        if lv is not None:
                            try:
                                tot_line_val = float(lv)
                                break
                            except (ValueError, TypeError):
                                pass

                dk_o_tix, dk_o_cash = dk_o
                dk_o_gap = (dk_o_cash - dk_o_tix) if (dk_o_tix is not None and dk_o_cash is not None) else None
                pk_o_tix, pk_o_cash = pk_o
                pk_o_gap = (pk_o_cash - pk_o_tix) if (pk_o_tix is not None and pk_o_cash is not None) else None
                pp_o_tix, pp_o_cash = pp_o
                pp_o_gap = (pp_o_cash - pp_o_tix) if (pp_o_tix is not None and pp_o_cash is not None) else None
                ci_o_tix, ci_o_cash = ci_o
                ci_o_gap = (ci_o_cash - ci_o_tix) if (ci_o_tix is not None and ci_o_cash is not None) else None
                sb_o_tix, sb_o_cash = sb_o
                sb_o_gap = (sb_o_cash - sb_o_tix) if (sb_o_tix is not None and sb_o_cash is not None) else None

                # Under gaps are negative of Over gaps
                dk_u_gap = (-dk_o_gap) if dk_o_gap is not None else None
                pk_u_gap = (-pk_o_gap) if pk_o_gap is not None else None
                pp_u_gap = (-pp_o_gap) if pp_o_gap is not None else None
                ci_u_gap = (-ci_o_gap) if ci_o_gap is not None else None
                sb_u_gap = (-sb_o_gap) if sb_o_gap is not None else None

                u_gaps = [g for g in (dk_u_gap, pk_u_gap, pp_u_gap, ci_u_gap, sb_u_gap) if g is not None]
                u_books_pos = sum(1 for g in u_gaps if g > 0)

                raw_cov_tot = raw.get("tickets_covers_t") if (isinstance(raw, dict) and raw.get("tickets_covers_t") is not None) else row.get("tickets_covers_t")
                raw_top10_tot = raw.get("top10_covers_t") if (isinstance(raw, dict) and raw.get("top10_covers_t") is not None) else row.get("top10_covers_t")
                try:
                    cov_o_pct = float(raw_cov_tot) if raw_cov_tot is not None else None
                except (ValueError, TypeError):
                    cov_o_pct = None
                try:
                    top10_o_pct = float(raw_top10_tot) if raw_top10_tot is not None else None
                except (ValueError, TypeError):
                    top10_o_pct = None

                cbb_tot_leaf_id = None
                cbb_tot_leaf_type = ""
                cbb_tot_leaf_title = ""
                cbb_tot_leaf_badge = ""
                cbb_tot_badge_text = ""

                # 7B: Contrarian Fade of Public Over Steam -> Under (66.0% Nov 2026 [W1 66.7%, W2 65.2%]; 72.0% w/ Covers Over>=55%; 84.6% on Cov>=60+PK>=5+PP>=10)
                if (
                    (dk_o_tix is not None and dk_o_gap is not None and pk_o_gap is not None and dk_o_tix >= 56.0 and dk_o_gap >= 9.0 and pk_o_gap >= 5.0)
                    or (cov_o_pct is not None and cov_o_pct >= 60.0 and pk_o_gap is not None and pk_o_gap >= 5.0 and pp_o_gap is not None and pp_o_gap >= 10.0)
                ):
                    cbb_tot_leaf_id = "CBB_Fade_PublicOver_Under"
                    cbb_tot_leaf_type = "fade"
                    cbb_tot_leaf_title = "CBB Fade Public Over Steam (Under)"
                    cbb_tot_leaf_badge = "🌳 🏀 CBB Fade Over Steam"
                    cbb_tot_badge_text = "🌳 🏀 CBB Fade Over Steam (68% Win)"
                # 7A: Early-Season Inflated High-Total Under Consensus (63.2% all-time, +20.6% ROI on 150+ totals)
                elif tot_line_val >= 150.0 and pp_u_gap is not None and pp_u_gap >= 10.0 and u_books_pos >= 2 and (dk_u_gap is None or dk_u_gap >= 0.0):
                    cbb_tot_leaf_id = "CBB_EarlySeason_Inflated_Under"
                    cbb_tot_leaf_type = "steam"
                    cbb_tot_leaf_title = "CBB High-Total Under Consensus (150+)"
                    cbb_tot_leaf_badge = "🌳 🏀 CBB 150+ Under Sharp"
                    cbb_tot_badge_text = "🌳 🏀 CBB 150+ Under Sharp (64% Win)"

                if cbb_tot_leaf_id is not None:
                    win_tot_side = tot_m_cbb.get("winning_side")
                    outcome = None
                    if win_tot_side:
                        outcome = "win" if ("under" == win_tot_side) else ("push" if win_tot_side == "push" else "loss")
                    qualifying_plays.append({
                        "market_key": "total",
                        "chosen_type": "decision_tree",
                        "leaf_id": cbb_tot_leaf_id,
                        "leaf_type": cbb_tot_leaf_type,
                        "leaf_title": cbb_tot_leaf_title,
                        "leaf_badge": cbb_tot_leaf_badge,
                        "recommended_pick": "under",
                        "badge_text": cbb_tot_badge_text,
                        "outcome": outcome,
                        "is_cbb_dt": True,
                    })

    # 🌳 🏥 HEALTH GRADE DECISION TREES (Tree & Hospital Red Cross 🏥)
    h_diff = row.get("health_diff")
    if h_diff is not None:
        f_diff = float(h_diff)
        abs_h_diff = abs(f_diff)
        rec_pick = "away" if f_diff > 0 else "home"
        sp_m = next((m for m in markets if m.get("key") == "spread"), None)

        if sp_m:
            outcome = None
            if sp_m.get("winning_side"):
                outcome = "win" if (rec_pick == sp_m["winning_side"]) else "loss"

            # Parse spread line to check underdog / favorite status
            line_val = parse_market_line_number(sp_m)
            abs_spread = abs(line_val) if line_val is not None else None
            is_dog = False
            is_fav = False
            if line_val is not None:
                # line_val > 0: Home is underdog (+spread), Away is favorite (-spread)
                # line_val < 0: Away is underdog (+spread), Home is favorite (-spread)
                if f_diff > 0 and line_val < 0:
                    is_dog = True
                elif f_diff < 0 and line_val > 0:
                    is_dog = True
                else:
                    is_fav = True

            # Calculate line movement towards favorite/healthy side
            raw = row.get("raw", {}) if isinstance(row.get("raw"), dict) else {}
            open_sp = raw.get("open") if raw.get("open") is not None else row.get("open")
            close_sp = raw.get("close") if raw.get("close") is not None else row.get("close")
            line_move = None
            try:
                if open_sp is not None and close_sp is not None:
                    f_open = float(open_sp)
                    f_close = float(close_sp)
                    line_move = abs(f_close) - abs(f_open)
            except (ValueError, TypeError):
                line_move = None

            # Check sharp book consensus and book divergence
            sharp_votes = 0
            valid_books = 0
            fav_cashes = []
            for src in sp_m.get("sources", []):
                t_val = src.get("tickets")
                c_val = src.get("cash")
                if t_val is not None and c_val is not None:
                    valid_books += 1
                    f_t = float(t_val)
                    f_c = float(c_val)
                    s_gap = f_c - f_t
                    # In market['sources'], s_gap > 0 is Home lean, s_gap < 0 is Away lean
                    if f_diff > 0:
                        fav_cashes.append(f_c)
                        if s_gap <= -5.0:
                            sharp_votes += 1
                    elif f_diff < 0:
                        fav_cashes.append(100.0 - f_c)
                        if s_gap >= 5.0:
                            sharp_votes += 1

            book_cash_spread = (max(fav_cashes) - min(fav_cashes)) if len(fav_cashes) >= 2 else 0.0
            is_football = sport_code in ("NFL", "CFB") or "NFL" in sport_code
            is_nba = sport_code in ("NBA", "BASKETBALL") or "NBA" in sport_code

            # Tree 1: 10+ Point Health Advantage (78.6% Win Rate)
            if abs_h_diff >= 10.0:
                qualifying_plays.append({
                    "market_key": "spread",
                    "chosen_type": "decision_tree",
                    "leaf_id": "H10",
                    "leaf_type": "health",
                    "leaf_title": "10+ Health Gap",
                    "leaf_badge": "🌳 🏥 Health Gap",
                    "recommended_pick": rec_pick,
                    "badge_text": "🌳 🏥 10+ Health Gap (79% Win)",
                    "outcome": outcome,
                })

            # Tree 2: Health Advantage on Underdogs
            if abs_h_diff >= 5.0 and is_dog:
                if is_nba:
                    qualifying_plays.append({
                        "market_key": "spread",
                        "chosen_type": "decision_tree",
                        "leaf_id": "NbaHealthDog",
                        "leaf_type": "health",
                        "leaf_title": "NBA Health Dog Steam",
                        "leaf_badge": "🏀 🏥 Health Dog Steam",
                        "recommended_pick": rec_pick,
                        "badge_text": "🏀 🏥 Health Dog Steam (64% Win)",
                        "outcome": outcome,
                    })
                elif is_football:
                    if valid_books >= 3 and sharp_votes >= 2:
                        qualifying_plays.append({
                            "market_key": "spread",
                            "chosen_type": "decision_tree",
                            "leaf_id": "SharpDog",
                            "leaf_type": "health",
                            "leaf_title": "Sharp Health Dog",
                            "leaf_badge": "🏈 🏥 Sharp Dog",
                            "recommended_pick": rec_pick,
                            "badge_text": "🏈 🏥 Health Dog + 2/3 Sharp (78% Win)",
                            "outcome": outcome,
                        })
                    else:
                        qualifying_plays.append({
                            "market_key": "spread",
                            "chosen_type": "decision_tree",
                            "leaf_id": "Dog",
                            "leaf_type": "health",
                            "leaf_title": "Health Underdog",
                            "leaf_badge": "🏈 🏥 Health Dog",
                            "recommended_pick": rec_pick,
                            "badge_text": "🏈 🏥 Health Underdog (84% Win)",
                            "outcome": outcome,
                        })
                else:
                    if valid_books >= 3 and sharp_votes >= 2:
                        qualifying_plays.append({
                            "market_key": "spread",
                            "chosen_type": "decision_tree",
                            "leaf_id": "SharpDog",
                            "leaf_type": "health",
                            "leaf_title": "Sharp Health Dog",
                            "leaf_badge": "🌳 🏥 Sharp Dog",
                            "recommended_pick": rec_pick,
                            "badge_text": "🌳 🏥 Health Dog + 2/3 Sharp (78% Win)",
                            "outcome": outcome,
                        })
                    else:
                        qualifying_plays.append({
                            "market_key": "spread",
                            "chosen_type": "decision_tree",
                            "leaf_id": "Dog",
                            "leaf_type": "health",
                            "leaf_title": "Health Underdog",
                            "leaf_badge": "🌳 🏥 Health Dog",
                            "recommended_pick": rec_pick,
                            "badge_text": "🌳 🏥 Health Underdog (84% Win)",
                            "outcome": outcome,
                        })

            # Tree 3: NFL Health Favorites Patterns (Sharp Multi-Book, Short Spread, Book Divergence)
            if is_fav and is_football and abs_h_diff >= 8.0:
                if sharp_votes >= 2 and (line_move is None or line_move >= 0.0):
                    qualifying_plays.append({
                        "market_key": "spread",
                        "chosen_type": "decision_tree",
                        "leaf_id": "SharpFav",
                        "leaf_type": "health",
                        "leaf_title": "Sharp Health Fav",
                        "leaf_badge": "🏈 🏥 Sharp Health Fav",
                        "recommended_pick": rec_pick,
                        "badge_text": "🏈 🏥 Sharp Health Fav (78% Win)",
                        "outcome": outcome,
                    })
                elif abs_spread is not None and abs_spread <= 3.5 and sharp_votes >= 1:
                    qualifying_plays.append({
                        "market_key": "spread",
                        "chosen_type": "decision_tree",
                        "leaf_id": "ShortSpreadFav",
                        "leaf_type": "health",
                        "leaf_title": "Short Spread Fav",
                        "leaf_badge": "🏈 🏥 Short Spread Fav",
                        "recommended_pick": rec_pick,
                        "badge_text": "🏈 🏥 Short Spread Fav (68% Win)",
                        "outcome": outcome,
                    })
                elif book_cash_spread >= 15.0 and (line_move is None or line_move >= 0.0):
                    qualifying_plays.append({
                        "market_key": "spread",
                        "chosen_type": "decision_tree",
                        "leaf_id": "SteamFav",
                        "leaf_type": "health",
                        "leaf_title": "Health Steam Fav",
                        "leaf_badge": "🏈 🏥 Health Steam Fav",
                        "recommended_pick": rec_pick,
                        "badge_text": "🏈 🏥 Health Steam Fav (64% Win)",
                        "outcome": outcome,
                    })

            # Tree 4: NBA Specific Health & Sharp Patterns (Basketball Emoji 🏀)
            if is_nba:
                opp_pick = "home" if rec_pick == "away" else "away"
                opp_outcome = None
                if sp_m.get("winning_side"):
                    opp_outcome = "win" if (opp_pick == sp_m["winning_side"]) else "loss"

                # Check sharp votes on opponent underdog
                opp_sharp_votes = 0
                for src in sp_m.get("sources", []):
                    t_val = src.get("tickets")
                    c_val = src.get("cash")
                    if t_val is not None and c_val is not None:
                        s_gap = float(c_val) - float(t_val)
                        if f_diff > 0 and s_gap >= 5.0:
                            opp_sharp_votes += 1
                        elif f_diff < 0 and s_gap <= -5.0:
                            opp_sharp_votes += 1

                # 🏀 🏥 NBA Fade Overpriced Health Favorite
                if is_fav and abs_h_diff >= 8.0 and opp_sharp_votes >= 1:
                    qualifying_plays.append({
                        "market_key": "spread",
                        "chosen_type": "decision_tree",
                        "leaf_id": "NbaFadeHealthFav",
                        "leaf_type": "fade",
                        "leaf_title": "Fade Health Favorite",
                        "leaf_badge": "🏀 🏥 Fade Health Fav",
                        "recommended_pick": opp_pick,
                        "badge_text": "🏀 🏥 Fade Health Fav (58% Win)",
                        "outcome": opp_outcome,
                    })

                # 🏀 🍃 NBA High Volume Sharp Dog Steam
                elif is_dog and volume >= 30000.0 and sharp_votes >= 1:
                    qualifying_plays.append({
                        "market_key": "spread",
                        "chosen_type": "decision_tree",
                        "leaf_id": "NbaSharpDog",
                        "leaf_type": "steam",
                        "leaf_title": "NBA Sharp Dog Steam",
                        "leaf_badge": "🏀 🍃 Sharp Dog Steam",
                        "recommended_pick": rec_pick,
                        "badge_text": "🏀 🍃 Sharp Dog Steam (58% Win)",
                        "outcome": outcome,
                    })

    if qualifying_plays:
        return {
            "qualifies": True,
            "chosen_type": "decision_tree",
            "plays": qualifying_plays,
            "chosen_market_key": qualifying_plays[0]["market_key"],
            "recommended_pick": qualifying_plays[0]["recommended_pick"],
            "badge_text": qualifying_plays[0]["badge_text"],
            "leaf_id": qualifying_plays[0]["leaf_id"],
            "leaf_badge": qualifying_plays[0]["leaf_badge"],
            "leaf_title": qualifying_plays[0]["leaf_title"],
            "outcome": qualifying_plays[0]["outcome"],
        }

    return {"qualifies": False, "plays": []}


def is_decision_tree_game(row, ruleset="default", min_sources=1):
    return evaluate_decision_tree_game(row, ruleset=ruleset, min_sources=min_sources)["qualifies"]


def evaluate_best_value_market(row, market, thresh=15.0, min_sources=1):
    """
    Evaluates a single market for 'Best Values' criteria:
    1. Unanimous agreement: All reporting bookmaker sources with non-trivial gap agree on the sharp side,
       and VSiN does not disagree.
    2. 7+ AI score: Market AI score >= 7.0 on the sharp side (or ungraded candidate; < 7.0 or opposing AI is penalized).
    3. Health score advantage: Team health differential favors the sharp side (or does not oppose it by >= 3 pts).
    4. RLM or LM hasn't sucked out all value: Oriented line movement in the pick direction has not steamed >= 15%.
    """
    if not market:
        return {"qualifies": False, "tier": 0, "score": 0.0, "avg_gap": 0.0}

    gap = market.get("combined_gap")
    sharp_pick = market.get("sharp_pick")
    sources = market.get("sources") or []
    src_cnt = len(sources)
    m_key = market.get("key")

    try:
        min_src = max(1, int(min_sources))
    except (ValueError, TypeError):
        min_src = 1

    if gap is None or not sharp_pick or src_cnt < min_src or abs(float(gap)) < 10.0:
        return {"qualifies": False, "tier": 0, "score": 0.0, "avg_gap": 0.0}

    f_gap = float(gap)
    abs_gap = abs(f_gap)
    avg_gap = abs_gap / float(max(1, src_cnt))

    # 1. Unanimous agreement across sources
    non_zero_gaps = [float(s["gap"]) for s in sources if s.get("gap") is not None and abs(float(s["gap"])) >= 2.0]
    opposing_sources = [g for g in non_zero_gaps if (g > 0) != (f_gap > 0)]
    is_unanimous_books = (len(non_zero_gaps) >= min_src and len(opposing_sources) == 0)

    vsin_disagrees = bool(market.get("vsin_disagreement"))
    vsin_side = market.get("vsin_consensus_side")
    if vsin_side and vsin_side != sharp_pick:
        vsin_disagrees = True

    is_unanimous = is_unanimous_books and not vsin_disagrees

    # 2. RLM or LM hasn't sucked out all value
    lm_pct = market.get("lm_pct")
    pick_lm = 0.0
    if lm_pct is not None:
        try:
            f_lm = float(lm_pct)
            pick_lm = f_lm if sharp_pick in ("home", "over") else -f_lm
        except (ValueError, TypeError):
            pick_lm = 0.0

    # If line already steamed >= 15% in the pick direction (or is_lm_big in pick direction), value is sucked out
    value_sucked_out = (pick_lm >= 15.0) or (bool(market.get("is_lm_big")) and pick_lm > 5.0)
    lm_preserves_value = not value_sucked_out
    has_rlm_bonus = bool(market.get("is_lm_highlight") and lm_preserves_value) or (-12.0 <= pick_lm <= 3.0)

    # 3. 7+ AI Score check
    betsy_sc = market.get("betsy_ai_score")
    vsin_sc = market.get("vsin_ai_score")
    raw_ai = betsy_sc if betsy_sc is not None else vsin_sc
    betsy_side = market.get("betsy_side")

    has_ai_7plus = False
    ai_disagrees = False
    ai_val = 0.0
    if raw_ai is not None:
        try:
            ai_val = float(raw_ai)
            if ai_val >= 7.0 and (not betsy_side or betsy_side == sharp_pick):
                has_ai_7plus = True
            elif ai_val > 0:
                ai_disagrees = True
        except (ValueError, TypeError):
            pass

    # 4. Health Score Advantage check
    h_diff = row.get("health_diff")
    side_health_edge = 0.0
    has_health_advantage = False
    health_opposes = False
    if h_diff is not None and m_key in ("spread", "moneyline"):
        try:
            fh = float(h_diff)
            # h_diff > 0 means Away is healthier; h_diff < 0 means Home is healthier
            side_health_edge = fh if sharp_pick == "away" else (-fh if sharp_pick == "home" else 0.0)
            if side_health_edge >= 3.0:
                has_health_advantage = True
            elif side_health_edge <= -3.0:
                health_opposes = True
        except (ValueError, TypeError):
            pass

    qualifies = (
        is_unanimous
        and lm_preserves_value
        and (not ai_disagrees)
        and (not health_opposes)
        and avg_gap >= min(float(thresh or 15.0), 15.0)
    )

    if qualifies:
        if has_ai_7plus and has_health_advantage:
            tier = 4
        elif has_ai_7plus:
            tier = 3
        elif has_health_advantage:
            tier = 2
        else:
            tier = 1
    else:
        tier = 0

    score = (
        (avg_gap * 1.5)
        + (25.0 if is_unanimous else 0.0)
        + (30.0 + ai_val * 3.0 if has_ai_7plus else (-25.0 if ai_disagrees else 0.0))
        + (max(0.0, side_health_edge) * 2.0 if has_health_advantage else (-20.0 if health_opposes else 0.0))
        + (12.0 if has_rlm_bonus else 0.0)
        - (40.0 if value_sucked_out else 0.0)
    )

    reasons = []
    if is_unanimous:
        reasons.append(f"Unanimous ({src_cnt}/{src_cnt})")
    if has_ai_7plus:
        reasons.append(f"AI {ai_val:.1f}")
    if has_health_advantage:
        reasons.append(f"Health +{side_health_edge:.1f}")
    if lm_preserves_value:
        if market.get("is_lm_highlight"):
            reasons.append("RLM")
        elif abs(pick_lm) < 5.0:
            reasons.append("Fresh Line")

    return {
        "qualifies": qualifies,
        "tier": tier,
        "score": round(score, 2),
        "avg_gap": round(avg_gap, 2),
        "is_unanimous": is_unanimous,
        "has_ai_7plus": has_ai_7plus,
        "has_health_advantage": has_health_advantage,
        "lm_preserves_value": lm_preserves_value,
        "market_key": m_key,
        "recommended_pick": sharp_pick,
        "badge_text": ("💎 Best Value: " + " • ".join(reasons)) if qualifies and reasons else "",
    }


def evaluate_best_value_game(row, thresh=25.0, min_sources=1):
    markets = row.get("markets") or []
    evals = [evaluate_best_value_market(row, m, thresh=thresh, min_sources=min_sources) for m in markets]
    valid = [e for e in evals if e.get("avg_gap", 0.0) > 0]
    if not valid:
        return {"qualifies": False, "has_any_signal": False, "tier": 0, "score": 0.0, "avg_gap": 0.0, "market_key": "spread"}
    best = max(valid, key=lambda e: (e.get("tier", 0), e.get("score", 0.0), e.get("avg_gap", 0.0)))
    best["has_any_signal"] = True
    return best


def is_per_source_game(row, thresh=25.0, min_sources=1):
    bv = evaluate_best_value_game(row, thresh=thresh, min_sources=min_sources)
    if bv.get("qualifies"):
        return True
    try:
        thresh_val = float(thresh)
    except (ValueError, TypeError):
        thresh_val = 25.0
    try:
        min_src = int(min_sources)
    except (ValueError, TypeError):
        min_src = 1
    for m in row.get("markets", []):
        gap = m.get("combined_gap")
        cnt = m.get("source_count", 0)
        if gap is not None and cnt and cnt >= min_src and cnt >= 1:
            req_gap = max(2, cnt) * thresh_val
            if abs(float(gap)) >= req_gap:
                ev = evaluate_best_value_market(row, m, thresh=thresh_val, min_sources=min_src)
                if ev.get("lm_preserves_value", True):
                    return True
    return False


def resolve_mobile_default_market(row, sort_key="individual_gap", active_filter=None, thresh=85):
    """
    Determines which market tab ('spread', 'moneyline', or 'total') should be active
    by default on mobile for a given game row so the user lands directly on the Top Signal
    or active filter/sort category.
    """
    markets = row.get("markets") or []
    if not markets:
        return "spread"

    if sort_key in ("spread", "moneyline", "total"):
        return sort_key

    if sort_key == "pre_ai_cs":
        ranked_pre = sorted(
            [(int(m.get("pre_ai_composite_score") or 0), abs(float(m.get("combined_gap") or 0.0)), m.get("key") or "spread") for m in markets],
            reverse=True,
        )
        if ranked_pre and ranked_pre[0][0] > 0:
            return ranked_pre[0][2]

    if sort_key in ("post_ai_cs", "stars_aligned", "composite", "composite_score"):
        comp_ranked = [
            (int(m.get("composite_score") or 0), abs(float(m.get("combined_gap") or 0.0)), m.get("key") or "spread")
            for m in markets
        ]
        if comp_ranked and comp_ranked[0][0] >= 0:
            comp_ranked.sort(reverse=True)
            if comp_ranked[0][0] > 0:
                return comp_ranked[0][2]

    for m in markets:
        if m.get("is_dt_chosen"):
            return m.get("key") or "spread"

    for m in markets:
        if m.get("is_combined_chosen"):
            return m.get("key") or "spread"

    if active_filter == "decision_tree":
        for m in markets:
            if m.get("dt_leaf_id"):
                return m.get("key") or "spread"

    if active_filter == "per_source" or sort_key in ("per_source", "best_values", "best_value", "avg_gap"):
        bv = evaluate_best_value_game(row)
        if bv.get("market_key"):
            return bv["market_key"]

    if active_filter == "ai" or sort_key == "ai_score":
        scored = []
        for m in markets:
            sc = m.get("betsy_ai_score") if m.get("betsy_ai_score") is not None else m.get("vsin_ai_score")
            if sc is not None:
                try:
                    scored.append((float(sc), abs(float(m.get("combined_gap") or 0.0)), m.get("key")))
                except (ValueError, TypeError):
                    pass
        if scored:
            scored.sort(reverse=True)
            return scored[0][2] or "spread"

    if active_filter == "vsin" or sort_key == "vsin_count":
        vsin_m = []
        for m in markets:
            cons = m.get("vsin_consensus")
            if cons and cons.get("agrees") and cons.get("count"):
                vsin_m.append((int(cons["count"]), abs(float(m.get("combined_gap") or 0.0)), m.get("key")))
        if vsin_m:
            vsin_m.sort(reverse=True)
            return vsin_m[0][2] or "spread"

    # Default / Top Signal: pick the market that qualifies as a top signal or has the largest abs(combined_gap)
    pos_thresh, neg_thresh = parse_top_signal_threshold(thresh)
    qualifying_top = []
    all_gaps = []
    for m in markets:
        gap = m.get("combined_gap")
        if gap is not None:
            f_gap = float(gap)
            abs_g = abs(f_gap)
            all_gaps.append((abs_g, m.get("source_count", 0), m.get("key")))
            if f_gap >= pos_thresh or f_gap <= neg_thresh:
                qualifying_top.append((abs_g, m.get("source_count", 0), m.get("key")))

    if qualifying_top:
        qualifying_top.sort(reverse=True)
        return qualifying_top[0][2] or "spread"
    if all_gaps:
        all_gaps.sort(reverse=True)
        return all_gaps[0][2] or "spread"
    return "spread"


def find_good_ai_candidates(rows, min_sources=2, thresh=85):
    """
    Identifies all unstarted/non-final good candidate plays (sports_data_id, market_key, pick)
    across the given board rows that do not yet have a completed or active AI grade.
    """
    candidates = []
    seen = set()
    pos_thresh, neg_thresh = parse_top_signal_threshold(thresh)

    for row in rows:
        if row.get("is_final"):
            continue
        gid = row.get("id")
        if not gid:
            continue

        if "max_composite_score" not in row:
            attach_composite_scores([row])

        dt_eval = evaluate_decision_tree_game(row, ruleset="default", min_sources=min_sources)
        dt_plays_by_mkt = {p.get("market_key"): p for p in dt_eval.get("plays", [])} if dt_eval.get("qualifies") else {}
        comp_plays = evaluate_composite_threshold_plays(row, min_sources=min_sources)
        comp_plays_by_mkt = {p["market_key"]: p for p in comp_plays}

        for m in row.get("markets", []):
            m_key = m.get("key")
            if m_key not in ("spread", "moneyline", "total"):
                continue

            # Skip if already has a Betsy AI score
            if m.get("betsy_ai_score") is not None:
                continue

            bv = evaluate_best_value_market(row, m, thresh=18.0, min_sources=min_sources)
            lm_preserves_value = bv.get("lm_preserves_value", True)

            sharp_pick = m.get("sharp_pick")
            gap = m.get("combined_gap")
            src_cnt = m.get("source_count", 0)
            f_gap = float(gap) if gap is not None else 0.0

            rec_pick = None
            priority_score = 0.0
            reason = ""

            # 1. Decision Tree play
            if m_key in dt_plays_by_mkt:
                rec_pick = dt_plays_by_mkt[m_key].get("recommended_pick")
                priority_score = 100.0 + abs(f_gap)
                reason = dt_plays_by_mkt[m_key].get("leaf_title") or "Decision Tree"
            # 2. Composite Score [B] Threshold play (Pre-AI [B] >= sport/market floor)
            elif m_key in comp_plays_by_mkt:
                cp = comp_plays_by_mkt[m_key]
                rec_pick = cp["recommended_pick"]
                priority_score = 90.0 + float(cp["pre_ai_score"])
                reason = f"Composite [B {cp['pre_ai_score']}] ≥ {cp['threshold']} ({cp['win_pct']})"
            # 3. Best Value (Unanimous + RLM/LM value intact + not opposed by health)
            elif lm_preserves_value and bv.get("qualifies") and sharp_pick:
                rec_pick = sharp_pick
                priority_score = 80.0 + float(bv.get("score", 0.0))
                reason = "Best Value (Unanimous)"
            # 4. Top Signal (gap >= pos_thresh or <= neg_thresh, or >= 70 with 2+ sources)
            elif lm_preserves_value and sharp_pick and src_cnt >= min_sources and (f_gap >= min(pos_thresh, 70.0) or f_gap <= max(neg_thresh, -70.0)):
                rec_pick = sharp_pick
                priority_score = 70.0 + abs(f_gap)
                reason = f"Top Signal ({f_gap:+.0f})"

            if rec_pick and (gid, m_key, rec_pick) not in seen:
                seen.add((gid, m_key, rec_pick))
                candidates.append({
                    "sports_data_id": gid,
                    "market": m_key,
                    "pick": rec_pick,
                    "priority": priority_score,
                    "reason": reason,
                    "matchup": f"{row.get('away_team', 'Away')} @ {row.get('home_team', 'Home')}",
                })

    candidates.sort(key=lambda x: -x["priority"])
    return candidates


def signal_level(gap):
    if gap is None:
        return "missing"
    magnitude = abs(float(gap))
    if magnitude >= 60:
        return "strong"
    if magnitude >= 30:
        return "watch"
    return "quiet"


def pressure_label(gap, cash_minus_tickets=False):
    if gap is None:
        return "No split"
    if gap > 0:
        return "Cash" if cash_minus_tickets else "Tickets"
    if gap < 0:
        return "Tickets" if cash_minus_tickets else "Cash"
    return "Even"


def bar_width(gap):
    if gap is None:
        return 1
    return max(1, min(100, int(round(abs(float(gap))))))


def bar_color(gap):
    if gap is None or gap == 0:
        return "var(--muted)"
    return "var(--amber)" if gap > 0 else "var(--green)"


def first_present(raw, fields, market_key=None):
    # First pass: look for valid non-zero line values
    for field in fields:
        value = raw.get(field)
        if value is None or value == "":
            continue

        # Reject alternate spread lines from Pikkit if they diverge wildly from DraftKings or consensus
        if market_key == "spread" and field == "close_spread_pk":
            dk_sp = raw.get("line_spread_dk")
            cl_sp = raw.get("close")
            try:
                val_f = float(value)
                if dk_sp not in (None, "") and abs(val_f - float(dk_sp)) >= 6.0:
                    continue
                elif cl_sp not in (None, "") and abs(val_f - float(cl_sp)) >= 6.0:
                    continue
            except (ValueError, TypeError):
                pass

        # Reject alternate total lines from Pikkit if they diverge wildly from DraftKings or consensus
        if market_key == "total" and field == "close_total_pk":
            dk_tot = raw.get("line_total_dk")
            cl_tot = raw.get("close_t") or raw.get("total")
            try:
                val_f = float(value)
                if dk_tot not in (None, "") and abs(val_f - float(dk_tot)) >= 8.0:
                    continue
                elif cl_tot not in (None, "") and abs(val_f - float(cl_tot)) >= 8.0:
                    continue
            except (ValueError, TypeError):
                pass

        try:
            num = float(value)
            if num != 0.0:
                return value
        except (ValueError, TypeError):
            return value

    # Second pass: if market is spread and all non-zero checks failed, allow 0.0 (Pick'em) if present
    if market_key == "spread":
        for field in fields:
            value = raw.get(field)
            if value is not None and value != "":
                if field == "close_spread_pk":
                    dk_sp = raw.get("line_spread_dk")
                    cl_sp = raw.get("close")
                    try:
                        val_f = float(value)
                        if dk_sp not in (None, "") and abs(val_f - float(dk_sp)) >= 6.0:
                            continue
                        elif cl_sp not in (None, "") and abs(val_f - float(cl_sp)) >= 6.0:
                            continue
                    except (ValueError, TypeError):
                        pass
                return value

    return None


def best_signal(markets):
    visible = [market for market in markets if market["combined_gap"] is not None]
    if not visible:
        return {"label": "No signal", "level": "missing", "value": None, "market_key": "spread"}
    market = max(visible, key=lambda item: abs(item["combined_gap"]))
    return {
        "market_key": market.get("key") or "spread",
        "label": market["label"],
        "level": market["level"],
        "value": market["combined_gap"],
        "value_label": market["combined_gap_label"],
    }


def format_top_signal_display(row, market, pick_override=None):
    away = row.get("away_team") or "Away"
    home = row.get("home_team") or "Home"
    key = market.get("key")
    gap = market.get("combined_gap")
    line_raw = market.get("line")

    side = pick_override
    if not side:
        if gap is not None and gap != 0:
            if key == "total":
                side = "over" if gap > 0 else "under"
            else:
                side = "home" if gap > 0 else "away"
        else:
            side = market.get("sharp_pick") or market.get("betsy_side") or market.get("vsin_consensus_side") or "home"

    if key == "total":
        line_str = str(line_raw) if line_raw is not None else ""
        side_upper = (side or "over").upper()
        display_game = f"{away} @ {home} {side_upper} {line_str}".strip()
        display_market = f"Total {side_upper} {line_str}".strip()

    elif key == "spread":
        try:
            line_val = float(line_raw) if line_raw is not None else 0.0
        except (ValueError, TypeError):
            line_val = 0.0

        if side == "home":
            spread_str = f"+{line_val:g}" if line_val > 0 else f"{line_val:g}"
            display_game = f"{away} @ {home} {spread_str}".strip()
            display_market = f"Spread {home} {spread_str}".strip()
        else:
            away_line = -line_val
            spread_str = f"+{away_line:g}" if away_line > 0 else f"{away_line:g}"
            display_game = f"{away} {spread_str} @ {home}".strip()
            display_market = f"Spread {away} {spread_str}".strip()

    elif key == "moneyline":
        try:
            line_val = float(line_raw) if line_raw is not None else 0.0
        except (ValueError, TypeError):
            line_val = 0.0

        if side == "away":
            raw = row.get("raw") if isinstance(row.get("raw"), dict) else row
            sport = (row.get("sport") or row.get("sport_prefix") or (raw.get("sport") if isinstance(raw, dict) else "") or "").upper().strip()
            is_soccer = sport in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport.startswith("SOC")
            if is_soccer:
                away_val = impute_three_way_soccer_moneyline(line_val)
            elif line_val < 0:
                away_val = abs(line_val) * 0.90
                if abs(line_val * 0.90 - int(abs(line_val) * 0.90)) == 0.5:
                    away_val = int(abs(line_val) * 0.90)
            elif line_val > 0:
                away_val = - (line_val * 1.10)
            else:
                away_val = 0.0
            ml_str = f"+{int(round(away_val))}" if away_val > 0 else f"{int(round(away_val))}" if away_val < 0 else "ML"
            display_game = f"{away} {ml_str} @ {home}".strip()
            display_market = f"Moneyline {away} {ml_str}".strip()
        else:
            ml_str = f"+{int(round(line_val))}" if line_val > 0 else f"{int(round(line_val))}" if line_val < 0 else "ML"
            display_game = f"{away} @ {home} {ml_str}".strip()
            display_market = f"Moneyline {home} {ml_str}".strip()
    else:
        display_game = f"{away} @ {home}"
        display_market = market.get("label", "")

    return display_game, display_market


class GameSummaryRef(str):
    def __new__(cls, label, game_id):
        obj = super().__new__(cls, label)
        obj.label = label
        obj.game_id = game_id
        obj.anchor = f"game-{game_id}"
        return obj
def summarize_rows(rows, min_side_gap=85, min_combined_side_gap=100, min_tt_gap=175, per_source_thresh=25.0, ai_thresh=7.8, min_sources=1, model_type="moe", top_signal_thresh=None):
    market_count = 0
    strong_count = 0
    watch_count = 0
    source_count = 0
    top_signal = None

    actionable_games = set()
    actionable_games_list = []
    seen_actionable = set()

    ai_graded_games = set()
    ai_graded_games_list = []
    seen_ai_graded = set()

    ai_picks_gt7_count = 0

    decision_tree_games = set()
    decision_tree_games_list = []
    seen_decision_tree = set()

    # Top signals (threshold configurable, supports asymmetric pos/neg)
    top_signals_candidates = []
    seen_top_signal_labels = set()
    pos_top_thresh, neg_top_thresh = parse_top_signal_threshold(
        top_signal_thresh if top_signal_thresh is not None else min_side_gap
    )

    # Historical Win/Loss Tally Tracking
    vsin_wins = 0
    vsin_losses = 0
    ai_wins = 0
    ai_losses = 0
    top_signal_wins = 0
    top_signal_losses = 0

    combined_wins = 0
    combined_losses = 0

    decision_tree_wins = 0
    decision_tree_losses = 0

    stars_aligned_games = set()
    stars_aligned_wins = 0
    stars_aligned_losses = 0
    stars_strong_wins = 0
    stars_strong_losses = 0

    per_source_wins = 0
    per_source_losses = 0

    try:
        min_src = int(min_sources)
    except (ValueError, TypeError):
        min_src = 1

    for row in rows:
        game_id = row.get("id")
        has_ai_grade = False

        # Check vsin_picks on row if attached
        if row.get("vsin_picks"):
            for p in row["vsin_picks"]:
                score = p.get("score")
                if score is not None and score != "-":
                    try:
                        f_score = float(score)
                        if f_score > 0:
                            has_ai_grade = True
                            pick_txt = p.get("text") or p.get("pick") or row.get("away_team", "")
                            disp_str = f"{clean_vsin_pick_text(pick_txt)} [AI: {f_score}]"
                            if disp_str not in seen_ai_graded:
                                seen_ai_graded.add(disp_str)
                                ai_graded_games_list.append(GameSummaryRef(disp_str, game_id))
                        if f_score >= 7.5:
                            ai_picks_gt7_count += 1
                    except (ValueError, TypeError):
                        pass

        # Index markets for this row
        spread_m = None
        ml_m = None
        total_m = None

        for market in row["markets"]:
            betsy_score = market.get("betsy_ai_score")
            vsin_score = market.get("vsin_ai_score")
            ai_score = betsy_score if betsy_score is not None else vsin_score

            if ai_score is not None:
                try:
                    score_val = float(ai_score)
                    if score_val > 0:
                        has_ai_grade = True
                        side_override = market.get("betsy_side") or market.get("vsin_consensus_side")
                        disp_g, _ = format_top_signal_display(row, market, pick_override=side_override)
                        display_str = f"{disp_g} [AI: {score_val}]"
                        if display_str not in seen_ai_graded:
                            seen_ai_graded.add(display_str)
                            ai_graded_games_list.append(GameSummaryRef(display_str, game_id))
                    if score_val >= 7.5:
                        ai_picks_gt7_count += 1
                except (ValueError, TypeError):
                    pass

            if market.get("key") == "spread":
                spread_m = market
            elif market.get("key") == "moneyline":
                ml_m = market
            elif market.get("key") == "total":
                total_m = market

            if market["combined_gap"] is None:
                continue
            market_count += 1
            source_count += market.get("source_count", 0)
            if market.get("level") == "strong":
                strong_count += 1
            elif market.get("level") == "watch":
                watch_count += 1

            gap_magnitude = abs(market["combined_gap"])
            if top_signal is None or gap_magnitude > abs(top_signal["combined_gap"]):
                display_game, display_market = format_top_signal_display(row, market)
                top_signal = {
                    **market,
                    "game": display_game,
                    "display_market": display_market,
                }

            # Single market top signal check (Spread, Moneyline, or Game Total matching pos/neg thresholds)
            raw_gap = market.get("combined_gap")
            if raw_gap is not None:
                f_gap = float(raw_gap)
                if (f_gap >= pos_top_thresh or f_gap <= neg_top_thresh) and market.get("source_count", 0) >= min_src:
                    disp_g, disp_m = format_top_signal_display(row, market)
                    label_str = f"{disp_g} (Gap: {abs(f_gap):g})"
                    if label_str not in seen_top_signal_labels:
                        seen_top_signal_labels.add(label_str)
                        top_signals_candidates.append((abs(f_gap), GameSummaryRef(label_str, game_id)))

            # Check actionable games: VSiN pick is on the SAME side as Betsy sharp lean (gap >= 30)
            sharp_side = (market.get("sharp_pick") or market.get("betsy_side") or "").lower()
            vsin_side = (market.get("vsin_consensus_side") or "").lower()
            if not vsin_side:
                v_opt = next((opt for opt in market.get("pick_options", []) if opt.get("is_vsin_consensus")), None)
                if v_opt:
                    vsin_side = (v_opt.get("value") or "").lower()

            is_same_side = bool(sharp_side and vsin_side and (sharp_side == vsin_side))
            gap_val = abs(market.get("combined_gap") or 0)
            if is_same_side and gap_val >= 30:
                actionable_games.add(game_id)
                disp_g, _ = format_top_signal_display(row, market, pick_override=sharp_side)
                if disp_g not in seen_actionable:
                    seen_actionable.add(disp_g)
                    actionable_games_list.append(GameSummaryRef(disp_g, game_id))

        if has_ai_grade:
            ai_graded_games.add(game_id)

        # Check Combined Side (Spread + ML) Gap respecting min_sources
        sp_gap = spread_m.get("combined_gap") if (spread_m and spread_m.get("source_count", 0) >= min_src) else None
        ml_gap = ml_m.get("combined_gap") if (ml_m and ml_m.get("source_count", 0) >= min_src) else None
        tot_gap = total_m.get("combined_gap") if (total_m and total_m.get("source_count", 0) >= min_src) else None

        combined_side_gap = None
        if sp_gap is not None and ml_gap is not None:
            combined_side_gap = sp_gap + ml_gap
            side_mag = abs(combined_side_gap)
            if side_mag >= min_combined_side_gap:
                side_team = row["home_team"] if combined_side_gap > 0 else row["away_team"]
                label_str = f"{row['away_team']} @ {row['home_team']} -> {side_team} Side Gap: +{side_mag:g} (Spread+ML)"
                if label_str not in seen_top_signal_labels:
                    seen_top_signal_labels.add(label_str)
                    top_signals_candidates.append((side_mag, GameSummaryRef(label_str, game_id)))

        # Check Implied Team Total Recommendation Signal
        if combined_side_gap is not None and tot_gap is not None:
            tt_magnitude = abs(combined_side_gap) + abs(tot_gap)
            if tt_magnitude >= min_tt_gap:
                if combined_side_gap < 0 and tot_gap > 0:
                    rec_team = row["away_team"]
                    rec_dir = "OVER"
                    is_home_team = False
                elif combined_side_gap < 0 and tot_gap < 0:
                    rec_team = row["home_team"]
                    rec_dir = "UNDER"
                    is_home_team = True
                elif combined_side_gap > 0 and tot_gap > 0:
                    rec_team = row["home_team"]
                    rec_dir = "OVER"
                    is_home_team = True
                else: # combined_side_gap > 0 and tot_gap < 0
                    rec_team = row["away_team"]
                    rec_dir = "UNDER"
                    is_home_team = False

                # Extract game total line T and home spread line S
                def parse_line_val(m_obj):
                    if not m_obj:
                        return 0.0
                    l_val = m_obj.get("line_label") or m_obj.get("line_value") or ""
                    try:
                        return float(l_val)
                    except (ValueError, TypeError):
                        return 0.0

                game_tot = parse_line_val(total_m)
                home_sp = parse_line_val(spread_m)

                implied_home_tt = (game_tot - home_sp) / 2.0
                implied_away_tt = (game_tot + home_sp) / 2.0

                target_tt_line = implied_home_tt if is_home_team else implied_away_tt
                rounded_tt_line = math.floor(target_tt_line * 2.0 + 0.5) / 2.0
                line_fmt = f"{rounded_tt_line:g}" if rounded_tt_line > 0 else ""

                label_str = f"{rec_team} Team Total {rec_dir} {line_fmt} (Gap: {tt_magnitude:g})".strip()
                if label_str not in seen_top_signal_labels:
                    seen_top_signal_labels.add(label_str)
                    top_signals_candidates.append((tt_magnitude, GameSummaryRef(label_str, game_id)))


        # Check Combined Signal Game (Graded per qualifying play!)
        comb_eval = evaluate_combined_signal_game(
            row,
            min_combined_side=min_combined_side_gap,
            min_tt=min_tt_gap,
            min_sources=min_src,
            min_individual_gap=min_side_gap,
        )
        if comb_eval["qualifies"]:
            for play in comb_eval.get("plays", []):
                p_out = play.get("outcome")
                if p_out == "win":
                    combined_wins += 1
                elif p_out == "loss":
                    combined_losses += 1

        # Check Decision Tree Optimal Plays (Multi-Sport & Tennis Models)
        dt_eval = evaluate_decision_tree_game(row, ruleset="default", min_sources=min_src)
        if dt_eval["qualifies"]:
            decision_tree_games.add(game_id)
            for play in dt_eval.get("plays", []):
                p_out = play.get("outcome")
                if p_out == "win":
                    decision_tree_wins += 1
                elif p_out == "loss":
                    decision_tree_losses += 1

                p_mkey = play.get("market_key")
                m_obj = next((m for m in row.get("markets", []) if m.get("key") == p_mkey), None)
                disp_g, _ = format_top_signal_display(row, m_obj or {"key": p_mkey}, pick_override=play.get("recommended_pick"))
                label_str = f"{disp_g} [{play.get('leaf_badge')}]"
                if label_str not in seen_decision_tree:
                    seen_decision_tree.add(label_str)
                    decision_tree_games_list.append(GameSummaryRef(label_str, game_id))

        # Tally Stars Aligned ([B] >= 60 multi-factor alignment; split_pts caps at 58 so >=60 requires 2+ stars aligning)
        if "max_composite_score" not in row:
            attach_composite_scores([row])
        best_game_sa = None
        best_game_strong = None
        for market in row.get("markets", []):
            market_src_cnt = market.get("source_count", 0)
            if market_src_cnt < min_src:
                continue
            sc_map = market.get("side_composites") or {}
            if len(sc_map) == 2:
                items = list(sc_map.items())
                (s1, d1), (s2, d2) = items[0], items[1]
                sc1 = int((d1 or {}).get("score") or 0)
                sc2 = int((d2 or {}).get("score") or 0)
                if sc1 != sc2:
                    best_s = s1 if sc1 > sc2 else s2
                    best_sc = max(sc1, sc2)
                    if best_sc >= 60:
                        stars_aligned_games.add(game_id)
                    w_side = market.get("winning_side")
                    if w_side and str(w_side).lower() != "push":
                        cand = (best_sc, abs(float(market.get("combined_gap") or 0.0)), str(w_side).lower() == str(best_s).lower())
                        if best_sc >= 60 and (best_game_sa is None or cand > best_game_sa):
                            best_game_sa = cand
                        if best_sc >= 58 and (best_game_strong is None or cand > best_game_strong):
                            best_game_strong = cand
        if best_game_sa is not None:
            if best_game_sa[2]:
                stars_aligned_wins += 1
            else:
                stars_aligned_losses += 1
        if best_game_strong is not None:
            if best_game_strong[2]:
                stars_strong_wins += 1
            else:
                stars_strong_losses += 1

        # Tally historical outcomes on finalized markets
        for market in row.get("markets", []):
            winning_side = market.get("winning_side")
            if not winning_side:
                continue

            market_src_cnt = market.get("source_count", 0)

            vsin_side = market.get("vsin_consensus_side")
            if vsin_side:
                if vsin_side == winning_side:
                    vsin_wins += 1
                else:
                    vsin_losses += 1

            betsy_side = market.get("betsy_side")
            b_sc = market.get("betsy_ai_score")
            v_sc = market.get("vsin_ai_score")
            ai_eval_pick = None
            if betsy_side and b_sc is not None and float(b_sc) >= ai_thresh:
                ai_eval_pick = betsy_side
            elif vsin_side and v_sc is not None and float(v_sc) >= ai_thresh:
                ai_eval_pick = vsin_side
            if ai_eval_pick:
                if ai_eval_pick == winning_side:
                    ai_wins += 1
                else:
                    ai_losses += 1

            gap = market.get("combined_gap")
            sharp_pick = market.get("sharp_pick")
            if gap is not None and sharp_pick and market_src_cnt >= min_src:
                f_gap = float(gap)
                if f_gap >= pos_top_thresh or f_gap <= neg_top_thresh:
                    if sharp_pick == winning_side:
                        top_signal_wins += 1
                    else:
                        top_signal_losses += 1

            # Per-Source outcomes (min gap = max(2, market_src_cnt) * per_source_thresh, and market_src_cnt >= min_src)
            if gap is not None and market_src_cnt and market_src_cnt >= min_src and market_src_cnt >= 1 and sharp_pick:
                req_gap = max(2, market_src_cnt) * float(per_source_thresh)
                if abs(float(gap)) >= req_gap:
                    if sharp_pick == winning_side:
                        per_source_wins += 1
                    else:
                        per_source_losses += 1

    # Sort top signals by magnitude descending
    top_signals_candidates.sort(key=lambda x: x[0], reverse=True)
    top_signals_list = [item[1] for item in top_signals_candidates]

    # If single market top_signal exists and qualifies, use top candidate
    if top_signals_list and top_signal is None:
        first_ref = top_signals_list[0]
        top_signal = {
            "game": first_ref.label,
            "label": "Top Signal",
            "combined_gap_label": str(first_ref.label),
        }

    vsin_tot = vsin_wins + vsin_losses
    vsin_pct = f"{(vsin_wins / vsin_tot * 100):.1f}%" if vsin_tot > 0 else "0.0%"

    ai_tot = ai_wins + ai_losses
    ai_pct = f"{(ai_wins / ai_tot * 100):.1f}%" if ai_tot > 0 else "0.0%"

    top_signal_tot = top_signal_wins + top_signal_losses
    top_signal_pct = f"{(top_signal_wins / top_signal_tot * 100):.1f}%" if top_signal_tot > 0 else "0.0%"

    comb_tot = combined_wins + combined_losses
    combined_pct = f"{(combined_wins / comb_tot * 100):.1f}%" if comb_tot > 0 else "0.0%"

    dt_tot = decision_tree_wins + decision_tree_losses
    decision_tree_pct = f"{(decision_tree_wins / dt_tot * 100):.1f}%" if dt_tot > 0 else "0.0%"

    sa_tot = stars_aligned_wins + stars_aligned_losses
    stars_aligned_pct = f"{(stars_aligned_wins / sa_tot * 100):.1f}%" if sa_tot > 0 else "0.0%"
    sa_strong_tot = stars_strong_wins + stars_strong_losses
    stars_strong_pct = f"{(stars_strong_wins / sa_strong_tot * 100):.1f}%" if sa_strong_tot > 0 else "0.0%"

    ps_tot = per_source_wins + per_source_losses
    per_source_pct = f"{(per_source_wins / ps_tot * 100):.1f}%" if ps_tot > 0 else "0.0%"

    return {
        "game_count": len(rows),
        "market_count": market_count,
        "strong_count": strong_count,
        "watch_count": watch_count,
        "avg_sources": round(source_count / market_count, 1) if market_count else 0,
        "top_signal": top_signal,
        "top_signals_list": top_signals_list,
        "top_signal_count": len(top_signals_list),
        "min_side_gap": min_side_gap,
        "min_combined_side_gap": min_combined_side_gap,
        "min_tt_gap": min_tt_gap,
        "per_source_thresh": per_source_thresh,
        "actionable_game_count": len(actionable_games),
        "actionable_games_list": actionable_games_list,
        "ai_graded_game_count": len(ai_graded_games),
        "ai_graded_games_list": ai_graded_games_list,
        "ai_high_consensus_count": ai_picks_gt7_count,
        "decision_tree_game_count": len(decision_tree_games),
        "decision_tree_games_list": decision_tree_games_list,
        "decision_tree_wins": decision_tree_wins,
        "decision_tree_losses": decision_tree_losses,
        "decision_tree_pct": decision_tree_pct,
        "stars_aligned_game_count": len(stars_aligned_games),
        "stars_aligned_wins": stars_aligned_wins,
        "stars_aligned_losses": stars_aligned_losses,
        "stars_aligned_pct": stars_aligned_pct,
        "stars_strong_wins": stars_strong_wins,
        "stars_strong_losses": stars_strong_losses,
        "stars_strong_pct": stars_strong_pct,
        "vsin_wins": vsin_wins,
        "vsin_losses": vsin_losses,
        "vsin_pct": vsin_pct,
        "ai_wins": ai_wins,
        "ai_losses": ai_losses,
        "ai_pct": ai_pct,
        "top_signal_wins": top_signal_wins,
        "top_signal_losses": top_signal_losses,
        "top_signal_pct": top_signal_pct,
        "combined_wins": combined_wins,
        "combined_losses": combined_losses,
        "combined_pct": combined_pct,
        "decision_tree_wins": decision_tree_wins,
        "decision_tree_losses": decision_tree_losses,
        "decision_tree_pct": decision_tree_pct,
        "per_source_wins": per_source_wins,
        "per_source_losses": per_source_losses,
        "per_source_pct": per_source_pct,
    }


def pick_options_for_market(market, row, sharp_pick="", market_obj=None):
    labels = {
        "away": row["away_team"],
        "home": row["home_team"],
        "over": "Over",
        "under": "Under",
        "pass": "Pass",
    }
    side_comps = (market_obj.get("side_composites") if isinstance(market_obj, dict) else None) or {}
    opts = []
    for pick in MARKET_PICK_OPTIONS[market]:
        if pick == "pass":
            continue
        sc_info = side_comps.get(pick) or {}
        score_val = sc_info.get("score", 0)
        tier_cls = sc_info.get("tier_class", "comp-neutral")
        tip_txt = sc_info.get("tooltip", "")
        opts.append(
            {
                "value": pick,
                "label": labels.get(pick, pick.title()),
                "is_sharp": pick == sharp_pick,
                "composite_score": score_val,
                "composite_tier_class": tier_cls,
                "composite_tooltip": tip_txt,
                "b_score": score_val,
                "b_tier_class": tier_cls,
                "b_tooltip": tip_txt,
            }
        )
    return opts


def consensus_label(counts):
    if not counts:
        return "No picks"
    counter = Counter(counts)
    pick, count = counter.most_common(1)[0]
    total = sum(counter.values())
    return f"{PICK_LABELS.get(pick, pick.title())} {count}/{total}"


def _to_number(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        value = float(value)
    try:
        return _clean_number(float(value))
    except (TypeError, ValueError):
        return None


def _clean_number(value):
    value = round(float(value), 2)
    return int(value) if value.is_integer() else value


def _format_percent(value):
    if value is None:
        return "-"
    return f"{value:g}%" if isinstance(value, float) else f"{value}%"


def _format_gap(value):
    if value is None:
        return "-"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:+.1f}"
    return f"{int(value):+d}"


def _format_line(value, market_key=None):
    if value is None:
        return "-"
    if isinstance(value, Decimal):
        value = float(value)

    if market_key == "moneyline":
        try:
            fval = float(value)
            if 1.01 <= abs(fval) <= 99.0:
                if fval >= 2.0:
                    ival = int(round((fval - 1.0) * 100.0))
                elif fval > 1.0:
                    ival = int(round(-100.0 / (fval - 1.0)))
                else:
                    ival = int(round(fval))
            else:
                ival = int(round(fval))
            return f"{ival:+d}" if ival != 0 else "0"
        except (ValueError, TypeError):
            return str(value)
    elif market_key == "spread":
        try:
            fval = float(value)
            if fval.is_integer():
                ival = int(fval)
                return f"{ival:+d}" if ival != 0 else "0"
            return f"{fval:+.1f}"
        except (ValueError, TypeError):
            return str(value)
    elif market_key == "total":
        try:
            fval = float(value)
            return f"{fval:.1f}"
        except (ValueError, TypeError):
            return str(value)
    else:
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)


def _format_money(value):
    if value is None:
        return "-"
    try:
        s = str(value).replace("$", "").replace(",", "").strip()
        return f"${float(s):,.0f}" if s else "-"
    except (ValueError, TypeError):
        return str(value)


def _format_count(value):
    if value is None:
        return "-"
    try:
        s = str(value).replace(",", "").strip()
        return f"{int(float(s)):,}" if s else "-"
    except (ValueError, TypeError):
        return str(value)


MLB_MAP = {
    'NYM': 'New York Mets', 'ATL': 'Atlanta Braves', 'PHI': 'Philadelphia Phillies',
    'WSH': 'Washington Nationals', 'WAS': 'Washington Nationals', 'MIA': 'Miami Marlins',
    'CHC': 'Chicago Cubs', 'MIL': 'Milwaukee Brewers', 'STL': 'St. Louis Cardinals',
    'CIN': 'Cincinnati Reds', 'PIT': 'Pittsburgh Pirates', 'LAD': 'Los Angeles Dodgers',
    'SD': 'San Diego Padres', 'SDP': 'San Diego Padres', 'SF': 'San Francisco Giants',
    'SFG': 'San Francisco Giants', 'ARI': 'Arizona Diamondbacks', 'AZ': 'Arizona Diamondbacks',
    'COL': 'Colorado Rockies', 'NYY': 'New York Yankees', 'BAL': 'Baltimore Orioles',
    'BOS': 'Boston Red Sox', 'TB': 'Tampa Bay Rays', 'TAM': 'Tampa Bay Rays',
    'TBR': 'Tampa Bay Rays', 'TOR': 'Toronto Blue Jays', 'CLE': 'Cleveland Guardians',
    'MIN': 'Minnesota Twins', 'DET': 'Detroit Tigers', 'CWS': 'Chicago White Sox',
    'CHW': 'Chicago White Sox', 'KC': 'Kansas City Royals', 'KCR': 'Kansas City Royals',
    'HOU': 'Houston Astros', 'TEX': 'Texas Rangers', 'SEA': 'Seattle Mariners',
    'OAK': 'Oakland Athletics', 'ATH': 'Oakland Athletics', 'LAA': 'Los Angeles Angels'
}


def remove_accents(s):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFKD', s or '') if not unicodedata.combining(c))


def norm_team(t):
    if not t:
        return ''
    if t.upper() in MLB_MAP:
        t = MLB_MAP[t.upper()]
    t = re.sub(r'\[.*?\]', '', t)
    return re.sub(r'[^a-z0-9]', '', remove_accents(t).lower())


try:
    from cfb_team_map import CFB_CUSTOM_MAP
except ImportError:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
    try:
        from cfb_team_map import CFB_CUSTOM_MAP
    except ImportError:
        CFB_CUSTOM_MAP = {}

CFB_ALIAS_GROUPS = [
    set(a.upper() for a in alias_list)
    for alias_list in CFB_CUSTOM_MAP.values()
]


def get_cfb_aliases(team_name):
    if not team_name:
        return set()
    t_clean = team_name.upper().strip()
    results = set()
    for grp in CFB_ALIAS_GROUPS:
        if any(a == t_clean or a in t_clean or t_clean in a for a in grp):
            results.update(grp)
    return results


def get_team_keywords(t_name):
    if not t_name:
        return []
    keywords = set()
    full_name = MLB_MAP.get(t_name.upper(), t_name).strip()
    keywords.add(full_name.lower())
    keywords.add(t_name.lower().strip())

    # Check CFB custom map
    for alias in get_cfb_aliases(full_name):
        keywords.add(alias.lower())
    for alias in get_cfb_aliases(t_name):
        keywords.add(alias.lower())

    # Split words
    tokens = re.findall(r"[A-Za-z0-9&]+", full_name)
    if len(tokens) >= 2:
        # School / City without mascot (e.g. "NC State" from "NC State Wolfpack", "New York" from "New York Yankees")
        keywords.add(" ".join(tokens[:-1]).lower())
        # Mascot alone (e.g. "Wolfpack", "Cavaliers", "Yankees")
        keywords.add(tokens[-1].lower())
        if len(tokens) >= 3:
            keywords.add(" ".join(tokens[:-2]).lower())
            keywords.add(" ".join(tokens[-2:]).lower())

    for tok in tokens:
        tok_lower = tok.lower()
        if len(tok_lower) >= 3 and tok_lower not in ("the", "and", "for", "city", "state"):
            keywords.add(tok_lower)

    return [k for k in keywords if k]


def team_matches_text(team_name, text):
    if not team_name or not text:
        return False
    txt_lower = text.lower()
    for kw in get_team_keywords(team_name):
        if not kw:
            continue
        if len(kw) <= 3:
            if re.search(r"\b" + re.escape(kw) + r"\b", txt_lower):
                return True
        else:
            if kw in txt_lower:
                return True
    return False


def is_derivative_or_prop(text, is_prop_db=False):
    if not text:
        return False
    if is_season_future_prop(text):
        return True
    txt = text.upper()
    prop_keywords = [
        "TEAM TOTAL", "TEAM TT", "TT", "F5", "FIRST 5", "FIRST FIVE", "1ST 5", "1ST FIVE",
        "1H", "1ST HALF", "FIRST HALF", "HALF", "1Q", "2Q", "3Q", "4Q", "1P", "2P", "3P",
        "STRIKEOUTS", "REBOUNDS", "ASSISTS", "POINTS", "OUTS", "H+R+RBI", "TOTAL BASES",
        "EARNED RUNS", "HOME RUNS", "ANYTIME TOUCHDOWN", "PASSING YARDS", "RUSHING YARDS"
    ]
    for kw in prop_keywords:
        if re.search(r'\b' + re.escape(kw) + r'\b', txt) or f"[{kw}]" in txt:
            return True

    # Standard game total or game side (e.g. "Yankees at Cubs - UNDER (6.5) (-115)")
    if re.search(r'\b(OVER|UNDER)\s*\(\d+(?:\.\d+)?\)', txt) or re.search(r'MONEY\s*LINE|RUN\s*LINE', txt):
        return False

    return bool(is_prop_db)


def categorize_vsin_pick(pick_text, away_team, home_team):
    if not pick_text:
        return None, None
    if is_season_future_prop(pick_text):
        return None, None
    if is_derivative_or_prop(pick_text):
        return None, None
    txt = pick_text.upper()

    # 1. Total Market
    if 'OVER' in txt or 'UNDER' in txt or 'TOTAL' in txt:
        if 'OVER' in txt:
            return 'total', 'over'
        elif 'UNDER' in txt:
            return 'total', 'under'

    away_match = team_matches_text(away_team, pick_text)
    home_match = team_matches_text(home_team, pick_text)

    side = None
    if away_match and not home_match:
        side = 'away'
    elif home_match and not away_match:
        side = 'home'
    elif away_match and home_match:
        m_team = re.search(r'(?:Run Line|Money Line|ML|Line)\s*-\s*([A-Za-z0-9\s]+?)(?:\(|\d|\+|-|vs|at)', pick_text, re.IGNORECASE)
        if m_team:
            target_str = m_team.group(1)
            if team_matches_text(away_team, target_str):
                side = 'away'
            elif team_matches_text(home_team, target_str):
                side = 'home'
        if not side:
            m_vs = re.search(r'([A-Za-z0-9\s]+?)\s+(?:vs\.?|at)\s+([A-Za-z0-9\s]+)', pick_text, re.IGNORECASE)
            if m_vs:
                t1 = m_vs.group(1)
                if team_matches_text(away_team, t1):
                    side = 'away'
                elif team_matches_text(home_team, t1):
                    side = 'home'

    if not side:
        return None, None

    if 'RUN LINE' in txt or 'SPREAD' in txt or 'RL' in txt or re.search(r'\([+-](?:[0-2]?\d(?:\.\d+)?|30(?:\.0)?)\)', txt):
        return 'spread', side

    return 'moneyline', side


def get_opposite_side(side):
    opposites = {
        "away": "home",
        "home": "away",
        "over": "under",
        "under": "over",
    }
    return opposites.get(side, side)


# Validated per-sport Top-3 AI models ranked by empirical Pearson R correlation with outcomes
DEFAULT_TOP3_R_MODELS_BY_SPORT = {
    "CBB": [("gemini", 0.377), ("gpt_oss", 0.245), ("openai", 0.120)],
    "NCAAB": [("gemini", 0.377), ("gpt_oss", 0.245), ("openai", 0.120)],
    "CFB": [("gpt_oss", 0.175), ("gemini", 0.104), ("openai", 0.087)],
    "NCAAF": [("gpt_oss", 0.175), ("gemini", 0.104), ("openai", 0.087)],
    "NBA": [("gemini", 0.117), ("openai", 0.052), ("gpt_oss", 0.041)],
    "WNBA": [("openai", 0.326), ("gemini", 0.228), ("gpt_oss", 0.087)],
    "NHL": [("claude", 0.258), ("gpt_oss", 0.181), ("gemini", 0.115)],
    "NFL": [("claude", 0.028), ("gpt_oss", 0.015), ("openai", 0.012)],
    "MLB": [("openai", 0.035), ("gemini", 0.011), ("claude", 0.008)],
    "TEN": [("gpt_oss", 0.151), ("claude", 0.065), ("gemini", 0.050)],
    "TENNIS": [("gpt_oss", 0.151), ("claude", 0.065), ("gemini", 0.050)],
    "DEFAULT": [("gemini", 0.150), ("gpt_oss", 0.140), ("openai", 0.120)],
}

_SPORT_R_CORR_CACHE = {"ts": 0.0, "by_sport": {}}


def get_top3_r_models_for_sport(sport):
    """
    Returns the Top 3 AI models (`[(provider, r_corr), ...]`) with the largest
    Pearson R correlation against graded outcomes for `sport`.
    """
    import time as _time
    sp_up = (sport or "").strip().upper()
    if sp_up.startswith("TEN"):
        sp_up = "TEN"
    elif sp_up in ("NCAAB", "CBB"):
        sp_up = "CBB"
    elif sp_up in ("NCAAF", "CFB"):
        sp_up = "CFB"

    now_ts = _time.time()
    if now_ts - _SPORT_R_CORR_CACHE["ts"] > 900.0 or not _SPORT_R_CORR_CACHE["by_sport"]:
        computed = {}
        model_cols = [
            ("openai", "score_openai"),
            ("gemini", "score_gemini"),
            ("claude", "score_claude"),
            ("gpt_oss", "score_gpt_oss"),
            # Grok is excluded from default Top-3 MoE averaging while GPT-OSS works;
            # fetch_betsy_ai_scores substitutes Grok automatically only if GPT-OSS is unavailable.
            ("kimi", "score_kimi"),
        ]
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                for sp_cand in ("CBB", "CFB", "NBA", "NFL", "NHL", "MLB", "WNBA", "TEN"):
                    corrs = []
                    for m_name, col in model_cols:
                        cursor.execute(
                            f"""
                            SELECT COUNT(*), CORR({col}::float, CASE WHEN result THEN 1.0 ELSE 0.0 END)
                            FROM temp.picks
                            WHERE UPPER(sport) LIKE %s AND result IS NOT NULL AND {col} IS NOT NULL
                            """,
                            (f"{sp_cand}%",),
                        )
                        row_c = cursor.fetchone()
                        if row_c and row_c[0] and int(row_c[0]) >= 8 and row_c[1] is not None:
                            corrs.append((m_name, round(float(row_c[1]), 4)))
                    if len(corrs) >= 2:
                        corrs.sort(key=lambda x: x[1], reverse=True)
                        # Pad to 3 models with default fallback if needed
                        seen_m = {x[0] for x in corrs}
                        for def_m, def_r in DEFAULT_TOP3_R_MODELS_BY_SPORT.get(sp_cand, DEFAULT_TOP3_R_MODELS_BY_SPORT["DEFAULT"]):
                            if len(corrs) < 3 and def_m not in seen_m:
                                corrs.append((def_m, def_r))
                                seen_m.add(def_m)
                        computed[sp_cand] = corrs[:3]
        except Exception:
            pass
        _SPORT_R_CORR_CACHE["ts"] = now_ts
        _SPORT_R_CORR_CACHE["by_sport"] = computed

    return (
        _SPORT_R_CORR_CACHE["by_sport"].get(sp_up)
        or DEFAULT_TOP3_R_MODELS_BY_SPORT.get(sp_up)
        or DEFAULT_TOP3_R_MODELS_BY_SPORT["DEFAULT"]
    )


def _compute_directional_composite_for_side(row, market, target_dir: float, side_key: str) -> dict:
    """
    Computes the 4-Factor Betsy Composite Score (B, 0..99) oriented specifically for `side_key`
    (`target_dir = -1.0` for Road/Away or Under; `target_dir = +1.0` for Home or Over).
    Flipping `target_dir` evaluates the symmetric opposite side of the market.
    """
    import math

    sources = market.get("sources") or []
    raw_gaps = [float(s["gap"]) for s in sources if s.get("gap") is not None]
    m_key = market.get("key") or "spread"
    sport = (row.get("sport") or row.get("sport_prefix") or "").upper()
    k = len(raw_gaps)

    if k == 0:
        return {
            "score": None,
            "pre_ai_score": 0,
            "rating": 0.0,
            "tier": "NEUTRAL",
            "tier_class": "comp-neutral",
            "n_eff": 0.0,
            "sd": 0.0,
            "agree_count": 0,
            "tooltip": "No split sources reporting for this market yet.",
        }

    # Orient each source's gap along target_dir (+ = favors this side, - = opposes this side)
    aligned_gaps = [target_dir * g for g in raw_gaps]
    dir_raw_sum = sum(aligned_gaps)
    pos_weights = [max(0.0, a) for a in aligned_gaps]
    agree_count = sum(1 for a in aligned_gaps if a >= 5.0)
    oppose_count = sum(1 for a in aligned_gaps if a <= -5.0)

    sum_w = sum(pos_weights)
    sum_w2 = sum(w * w for w in pos_weights)
    n_eff = (sum_w * sum_w) / sum_w2 if sum_w2 > 0 else 0.0

    mean_a = (sum(aligned_gaps) / k) if k > 0 else 0.0
    variance_a = (sum((a - mean_a) ** 2 for a in aligned_gaps) / k) if k > 1 else 0.0
    sd_a = math.sqrt(variance_a)
    cv_a = sd_a / max(10.0, abs(mean_a)) if k > 1 else 0.0

    capped_sum = sum(min(w, 32.0) for w in pos_weights)
    balance_ratio = math.sqrt(n_eff / max(1.0, float(k))) if k > 0 else 0.0
    low_var_factor = 1.0 / (1.0 + 0.35 * cv_a)
    breadth_bonus = 4.8 * agree_count - 3.5 * oppose_count
    effective_gap = capped_sum * balance_ratio * low_var_factor + breadth_bonus

    if effective_gap >= 0:
        split_pts = min(58.0, 14.0 + 44.0 * (1.0 - math.exp(-effective_gap / 52.0)))
    else:
        # Smooth symmetric decay when books oppose this side (yields 2..14 pts depending on opposition depth)
        opp_mag = abs(min(0.0, dir_raw_sum)) + 4.0 * oppose_count
        split_pts = max(2.0, 14.0 * math.exp(-opp_mag / 55.0))

    # 3. Top-3 Highest-R Correlated AI Models Score (-12 .. +20 pts oriented to side_key)
    top3_models = get_top3_r_models_for_sport(sport)
    ai_val = market.get("top3_ai_score") or market.get("betsy_ai_score") or market.get("vsin_ai_score")
    ai_pts = 0.0
    ai_note = "Pending (Pre-AI Base)"
    if ai_val is not None:
        try:
            f_ai = float(ai_val)
            eval_pick = market.get("betsy_eval_pick") or market.get("betsy_side") or market.get("vsin_consensus_side") or market.get("sharp_pick")
            same_pick_evaluated = (eval_pick == side_key) if eval_pick else (dir_raw_sum >= 0)
            if same_pick_evaluated:
                if f_ai >= 5.5:
                    ai_pts = min(20.0, (f_ai - 5.0) * 4.4)
                elif f_ai <= 4.5:
                    ai_pts = max(-12.0, (f_ai - 5.0) * 3.0)
            else:
                if f_ai >= 5.5:
                    ai_pts = -min(12.0, (f_ai - 5.0) * 3.0)
                elif f_ai <= 3.5:
                    ai_pts = min(10.0, (5.0 - f_ai) * 2.5)
            m_names = "+".join(m[0].upper() for m in top3_models[:3])
            ai_note = f"{f_ai:.1f}/10 (Top-3 R: {m_names})"
        except (ValueError, TypeError):
            pass

    # 4A. RLM / Line Movement Confluence (-2.5 .. +10 pts oriented to target_dir)
    lm_pts = 0.0
    lm_pct = market.get("lm_pct")
    if lm_pct is not None:
        try:
            f_lm = float(lm_pct)
            lm_aligned = (f_lm * target_dir) > 0
            if lm_aligned and abs(f_lm) >= 1.5:
                lm_pts = min(7.0, abs(f_lm) * 0.45)
                if market.get("is_lm_highlight") or market.get("is_public_rlm"):
                    lm_pts += 2.0
                if market.get("is_lm_big"):
                    lm_pts += 1.5
                lm_pts = min(10.0, lm_pts)
            elif not lm_aligned and abs(f_lm) >= 3.0:
                lm_pts = -2.5
        except (ValueError, TypeError):
            pass

    # 4B. SIC Health Grade Gap Confluence (-2.0 .. +6.0 pts for spread/ML oriented to target_dir)
    health_pts = 0.0
    h_diff = row.get("health_diff")
    if h_diff is not None and m_key in ("spread", "moneyline"):
        try:
            # raw_diff = away_health - home_health; target_dir > 0 is Home, target_dir < 0 is Away
            side_health_edge = (-float(h_diff)) if target_dir > 0 else float(h_diff)
            if side_health_edge >= 3.0:
                health_pts = min(6.0, side_health_edge * 0.45)
            elif side_health_edge <= -5.0:
                health_pts = -2.0
        except (ValueError, TypeError):
            pass

    # 4C. Covers Top 10% Consensus Confluence (0 .. 6 pts oriented to target_dir)
    covers_pts = 0.0
    if m_key == "total":
        cov_top10 = row.get("top10_covers_t")
        cov_norm = row.get("tickets_covers_t")
    elif m_key == "moneyline" and row.get("top10_covers_ml") is not None:
        cov_top10 = row.get("top10_covers_ml")
        cov_norm = row.get("tickets_covers_ml")
    else:
        cov_top10 = row.get("top10_covers") if row.get("top10_covers") is not None else row.get("top10_covers_ml")
        cov_norm = row.get("tickets_covers") if row.get("tickets_covers") is not None else row.get("tickets_covers_ml")

    if cov_top10 is not None:
        try:
            if m_key == "total":
                side_top10_pct = float(cov_top10) if target_dir > 0 else (100.0 - float(cov_top10))
                side_norm_pct = (float(cov_norm) if target_dir > 0 else (100.0 - float(cov_norm))) if cov_norm is not None else side_top10_pct
            else:
                side_top10_pct = (100.0 - float(cov_top10)) if target_dir > 0 else float(cov_top10)
                side_norm_pct = ((100.0 - float(cov_norm)) if target_dir > 0 else float(cov_norm)) if cov_norm is not None else side_top10_pct

            top10_div = side_top10_pct - side_norm_pct
            if side_top10_pct >= 55.0:
                covers_pts += min(4.0, (side_top10_pct - 50.0) * 0.16)
            if top10_div >= 6.0:
                covers_pts += min(2.5, top10_div * 0.15)
            covers_pts = min(6.0, covers_pts)
        except (ValueError, TypeError):
            pass

    pre_ai_composite = max(1.0, min(80.0, split_pts + lm_pts + health_pts + covers_pts))
    pre_ai_int = int(round(pre_ai_composite))
    total_composite = max(1.0, min(99.0, pre_ai_composite + ai_pts))
    comp_int = int(round(total_composite))
    comp_10 = round(total_composite / 10.0, 1)

    if comp_int >= 75:
        tier = "ELITE"
        tier_class = "comp-elite"
    elif comp_int >= 58:
        tier = "STRONG"
        tier_class = "comp-strong"
    elif comp_int >= 40:
        tier = "SOLID"
        tier_class = "comp-solid"
    else:
        tier = "NEUTRAL"
        tier_class = "comp-neutral"

    side_label = (
        row.get("away_team", "Away") if side_key == "away"
        else (row.get("home_team", "Home") if side_key == "home" else side_key.upper())
    )
    tooltip = (
        f"Betsy Composite Score [B] for {side_label}: {comp_int}/99 ({comp_10}/10 · {tier}) | Pre-AI Base: {pre_ai_int}/80\n"
        f"• 1+2. Directional Splits: {dir_raw_sum:+.0f}% raw ({n_eff:.1f} eff. src, σ={sd_a:.1f}%, {agree_count}/{k} agree) → +{split_pts:.1f} pts\n"
        f"• 3. RLM/LM ({lm_pts:+.1f}) + Health ({health_pts:+.1f}) + Covers ({covers_pts:+.1f}) → Pre-AI Base = {pre_ai_int}\n"
        f"• 4. AI Modifier ({ai_note}): {ai_pts:+.1f} pts → Final B = {comp_int}"
    )

    return {
        "score": comp_int,
        "pre_ai_score": pre_ai_int,
        "rating": comp_10,
        "tier": tier,
        "tier_class": tier_class,
        "n_eff": round(n_eff, 1),
        "sd": round(sd_a, 1),
        "agree_count": agree_count,
        "tooltip": tooltip,
    }


def compute_market_composite_score(row, market):
    """
    Computes directional 4-Factor Betsy Composite Scores [B] for BOTH sides of a market
    (`away` & `home` for Spread/ML; `over` & `under` for Total) and attaches them to
    `market['side_composites']` and `market['pick_options']`, while setting `market['composite_score']`
    to the stronger side's score for sorting.
    """
    m_key = market.get("key") or "spread"
    if m_key == "total":
        over_comp = _compute_directional_composite_for_side(row, market, 1.0, "over")
        under_comp = _compute_directional_composite_for_side(row, market, -1.0, "under")
        side_composites = {"over": over_comp, "under": under_comp}
        best_side_key = "over" if (over_comp["score"] or 0) >= (under_comp["score"] or 0) else "under"
    else:
        away_comp = _compute_directional_composite_for_side(row, market, -1.0, "away")
        home_comp = _compute_directional_composite_for_side(row, market, 1.0, "home")
        side_composites = {"away": away_comp, "home": home_comp}
        best_side_key = "home" if (home_comp["score"] or 0) >= (away_comp["score"] or 0) else "away"

    best_comp = side_composites[best_side_key]
    comp_int = best_comp["score"] or 0

    market["side_composites"] = side_composites
    market["best_composite_side"] = best_side_key
    market["pre_ai_composite_score"] = best_comp["pre_ai_score"]
    market["composite_score"] = comp_int
    market["composite_rating"] = best_comp["rating"]
    market["composite_tier"] = best_comp["tier"]
    market["composite_tier_class"] = best_comp["tier_class"]
    market["composite_n_eff"] = best_comp["n_eff"]
    market["composite_sd"] = best_comp["sd"]
    market["composite_agree_count"] = best_comp["agree_count"]
    market["composite_tooltip"] = best_comp["tooltip"]

    for opt in market.get("pick_options") or []:
        sc_info = side_composites.get(opt.get("value"))
        if sc_info:
            opt["composite_score"] = sc_info["score"]
            opt["composite_tier_class"] = sc_info["tier_class"]
            opt["composite_tooltip"] = sc_info["tooltip"]

    return comp_int


def get_sport_composite_threshold(sport: str, m_key: str) -> tuple:
    sp = (sport or "").upper()
    if m_key == "total":
        return 50, "60.1%"
    if sp == "NHL" and m_key == "moneyline":
        return 36, "62.4%"
    if sp in ("NFL", "NBA"):
        return 44, "62.6%"
    if sp in ("MLB", "CBB"):
        return 50, "60.6%"
    if sp == "CFB":
        return 53, "66.7%"
    return 50, "60.5%"


def compute_side_composite_score(row, market, side_pick: str) -> dict:
    """
    Evaluates the 0–99 Betsy Composite Score [B] specifically for `side_pick`
    ('away' or 'home' for spread/ML; 'under' or 'over' for total), plus the
    counterfactual Road <-> Home venue-flipped [B] score.
    """
    import math

    sources = market.get("sources") or []
    raw_gaps = [float(s["gap"]) for s in sources if s.get("gap") is not None]
    m_key = market.get("key") or "spread"
    sport = (row.get("sport") or row.get("sport_prefix") or "").upper()
    sport_thresh, thresh_win_pct = get_sport_composite_threshold(sport, m_key)

    side_dir = 1.0 if side_pick in ("home", "over") else -1.0
    k = len(raw_gaps)

    aligned_gaps = [side_dir * g for g in raw_gaps]
    pos_weights = [max(0.0, a) for a in aligned_gaps]
    agree_count = sum(1 for a in aligned_gaps if a >= 5.0)
    oppose_count = sum(1 for a in aligned_gaps if a <= -5.0)

    sum_w = sum(pos_weights)
    sum_w2 = sum(w * w for w in pos_weights)
    n_eff = (sum_w * sum_w) / sum_w2 if sum_w2 > 0 else 0.0

    mean_a = (sum(aligned_gaps) / k) if k > 0 else 0.0
    variance_a = (sum((a - mean_a) ** 2 for a in aligned_gaps) / k) if k > 1 else 0.0
    sd_a = math.sqrt(variance_a)
    cv_a = sd_a / max(10.0, abs(mean_a)) if k > 1 else 0.0

    capped_sum = sum(min(w, 32.0) for w in pos_weights)
    balance_ratio = math.sqrt(n_eff / max(1.0, float(k))) if k > 0 else 0.0
    low_var_factor = 1.0 / (1.0 + 0.35 * cv_a)
    breadth_bonus = 4.8 * agree_count - 3.5 * oppose_count
    effective_gap = capped_sum * balance_ratio * low_var_factor + breadth_bonus
    split_pts = max(0.0, min(58.0, 58.0 * (1.0 - math.exp(-max(0.0, effective_gap) / 55.0)))) if sum_w > 0 else 0.0

    # AI modifier oriented to `side_pick`
    top3_models = get_top3_r_models_for_sport(sport)
    ai_val = market.get("top3_ai_score") or market.get("betsy_ai_score") or market.get("vsin_ai_score")
    ai_pts = 0.0
    ai_note = "Pending (Pre-AI Base)"
    if ai_val is not None:
        try:
            f_ai = float(ai_val)
            eval_pick = market.get("betsy_eval_pick") or market.get("betsy_side") or market.get("vsin_consensus_side") or market.get("sharp_pick")
            same_pick = (eval_pick == side_pick) if eval_pick else (sum(aligned_gaps) >= 0)
            if same_pick:
                if f_ai >= 5.5:
                    ai_pts = min(20.0, (f_ai - 5.0) * 4.4)
                elif f_ai <= 4.5:
                    ai_pts = max(-12.0, (f_ai - 5.0) * 3.0)
            else:
                if f_ai >= 5.5:
                    ai_pts = -min(12.0, (f_ai - 5.0) * 3.0)
                elif f_ai <= 3.5:
                    ai_pts = min(12.0, (5.0 - f_ai) * 3.0)
            m_names = "+".join(m[0].upper() for m in top3_models[:3])
            ai_note = f"{f_ai:.1f}/10 ({m_names})"
        except (ValueError, TypeError):
            pass

    # RLM / Line Movement oriented to `side_pick`
    lm_pts = 0.0
    lm_pct = market.get("lm_pct")
    if lm_pct is not None:
        try:
            f_lm = float(lm_pct)
            if (f_lm * side_dir) > 0 and abs(f_lm) >= 1.5:
                lm_pts = min(7.0, abs(f_lm) * 0.45)
                if market.get("is_lm_highlight"):
                    lm_pts += 2.0
                if market.get("is_lm_big"):
                    lm_pts += 1.5
                lm_pts = min(10.0, lm_pts)
            elif (f_lm * side_dir) < 0 and abs(f_lm) >= 3.0:
                lm_pts = -2.5
        except (ValueError, TypeError):
            pass

    # SIC Health Grade oriented to `side_pick`
    health_pts = 0.0
    h_diff = row.get("health_diff")
    if h_diff is not None and m_key in ("spread", "moneyline"):
        try:
            side_health_edge = (-float(h_diff)) if side_dir > 0 else float(h_diff)
            if side_health_edge >= 3.0:
                health_pts = min(6.0, side_health_edge * 0.45)
            elif side_health_edge <= -5.0:
                health_pts = -2.0
        except (ValueError, TypeError):
            pass

    # Covers Top 10% oriented to `side_pick`
    covers_pts = 0.0
    if m_key == "total":
        cov_top10 = row.get("top10_covers_t")
        cov_norm = row.get("tickets_covers_t")
    elif m_key == "moneyline" and row.get("top10_covers_ml") is not None:
        cov_top10 = row.get("top10_covers_ml")
        cov_norm = row.get("tickets_covers_ml")
    else:
        cov_top10 = row.get("top10_covers") if row.get("top10_covers") is not None else row.get("top10_covers_ml")
        cov_norm = row.get("tickets_covers") if row.get("tickets_covers") is not None else row.get("tickets_covers_ml")

    if cov_top10 is not None:
        try:
            if m_key == "total":
                side_top10 = float(cov_top10) if side_dir > 0 else (100.0 - float(cov_top10))
                side_norm = (float(cov_norm) if side_dir > 0 else (100.0 - float(cov_norm))) if cov_norm is not None else side_top10
            else:
                side_top10 = (100.0 - float(cov_top10)) if side_dir > 0 else float(cov_top10)
                side_norm = ((100.0 - float(cov_norm)) if side_dir > 0 else float(cov_norm)) if cov_norm is not None else side_top10
            top10_div = side_top10 - side_norm
            if side_top10 >= 55.0:
                covers_pts += min(4.0, (side_top10 - 50.0) * 0.16)
            if top10_div >= 6.0:
                covers_pts += min(2.5, top10_div * 0.15)
            covers_pts = min(6.0, covers_pts)
        except (ValueError, TypeError):
            pass

    # Venue prior & Road <-> Home flip counterfactual (Sides / ML)
    venue_adj = 0.0
    flipped_delta = 0.0
    if m_key in ("spread", "moneyline") and (split_pts > 0 or lm_pts > 0 or ai_pts != 0):
        has_circa_or_rlm = bool(market.get("is_lm_highlight")) or any(
            (s.get("key") == "circa" and s.get("gap") is not None and (float(s["gap"]) * side_dir) >= 8.0)
            for s in sources
        )
        if side_pick == "away":
            venue_adj = 1.5 if split_pts >= 8.0 else 0.0
            # If flipped to Home, loses +1.5 road resilience (-1.5 if unbacked by Circa/RLM) + slight +1.5 AI home bump
            flipped_delta = (-1.5 if has_circa_or_rlm else -3.0) + (1.5 if ai_pts > 0 else 0.0)
        elif side_pick == "home":
            venue_adj = 0.0 if has_circa_or_rlm else (-1.5 if split_pts > 0 else 0.0)
            # If flipped to Road, strip ~2.5 pts LLM home bias & unconfirmed home tax unless backed
            flipped_delta = (-2.5 if ai_pts > 0 else 0.0) + (1.5 if has_circa_or_rlm else -2.0)

    pre_ai_val = max(0.0, min(80.0, split_pts + lm_pts + health_pts + covers_pts + venue_adj))
    pre_ai_int = int(round(pre_ai_val))
    comp_val = max(0.0, min(99.0, pre_ai_val + ai_pts)) if (k > 0 or ai_val is not None) else 0.0
    comp_int = int(round(comp_val))

    flipped_val = max(0.0, min(99.0, comp_val + flipped_delta)) if comp_int > 0 else 0.0
    flipped_int = int(round(flipped_val))

    eff_thresh = 54 if agree_count >= 5 and sport_thresh < 54 else sport_thresh
    clears_thresh = comp_int >= sport_thresh and comp_int > 0
    is_home_only = bool(
        m_key in ("spread", "moneyline")
        and side_pick == "home"
        and clears_thresh
        and flipped_int < sport_thresh
    )

    if comp_int >= 75:
        tier_class = "comp-elite"
    elif comp_int >= 58:
        tier_class = "comp-strong"
    elif comp_int >= sport_thresh:
        tier_class = "comp-solid"
    else:
        tier_class = "comp-neutral"

    if m_key in ("spread", "moneyline"):
        if comp_int == 0:
            flip_line = "No split/AI signal yet"
        elif is_home_only:
            flip_line = f"🏠 Home-Scenario Only: Flipped to Road = B {flipped_int} (drops below {sport} B≥{sport_thresh})"
        elif clears_thresh:
            flip_line = f"✅ Venue-Proof: Flipped Road↔Home = B {flipped_int} (still ≥ {sport} B≥{sport_thresh})"
        else:
            flip_line = f"🔄 Road↔Home Flipped Score: B {flipped_int} ({sport} floor: B≥{sport_thresh})"
    else:
        flip_line = f"🎯 {sport} Totals Pre-AI Floor: B≥{sport_thresh} ({thresh_win_pct} hist. win%)"

    tooltip = (
        f"[B {comp_int}] {side_pick.upper()} Composite (Pre-AI: {pre_ai_int}/80 · {sport} Floor B≥{sport_thresh} = {thresh_win_pct}) — Click for Glossary\n"
        f"• Splits: +{split_pts:.1f} pts ({agree_count}/{k} books agree) | RLM/LM: {lm_pts:+.1f} | Health: {health_pts:+.1f} | Top10%: +{covers_pts:.1f}\n"
        f"• AI Modifier ({ai_note}): {ai_pts:+.1f} pts\n"
        f"• {flip_line}"
    )

    return {
        "score": comp_int,
        "pre_ai": pre_ai_int,
        "flipped_score": flipped_int,
        "is_home_only": is_home_only,
        "clears_thresh": clears_thresh,
        "thresh": eff_thresh,
        "tier_class": tier_class,
        "tooltip": tooltip,
    }


def attach_composite_scores(rows):
    if not rows:
        return
    for r in rows:
        max_c = 0
        for m in r.get("markets") or []:
            c_val = compute_market_composite_score(r, m)
            m_key = m.get("key") or "spread"
            side_pair = ("under", "over") if m_key == "total" else ("away", "home")
            s_neg = compute_side_composite_score(r, m, side_pair[0])
            s_pos = compute_side_composite_score(r, m, side_pair[1])
            m["side_composites"] = {side_pair[0]: s_neg, side_pair[1]: s_pos}
            best_two_sided = max(c_val, s_neg["score"], s_pos["score"])
            m["composite_score"] = best_two_sided
            if best_two_sided > max_c:
                max_c = best_two_sided
        r["max_composite_score"] = max_c
    balance_row_market_notes(rows)


def evaluate_composite_threshold_plays(row, min_sources=2):
    """
    Identifies all markets on a normalized board row whose Pre-AI Betsy Composite
    Score [B] meets or exceeds the sport/market floor from
    `get_sport_composite_threshold(sport, market_key)` (with at least `min_sources`
    reporting books).

    Returns a list of play dicts ordered by sport-preferred market priority and
    descending Pre-AI [B] score.
    """
    if not row:
        return []

    if "max_composite_score" not in row:
        attach_composite_scores([row])

    sport = (row.get("sport") or row.get("sport_prefix") or "").upper()
    plays = []

    for m in row.get("markets") or []:
        m_key = (m.get("key") or "").lower().strip()
        if m_key not in ("spread", "moneyline", "total"):
            continue
        m_src = int(m.get("source_count") or len([s for s in (m.get("sources") or []) if s.get("gap") is not None]))
        if m_src < int(min_sources):
            continue

        sport_thresh, thresh_win_pct = get_sport_composite_threshold(sport, m_key)
        side_pair = ("under", "over") if m_key == "total" else ("away", "home")
        side_comps = m.get("side_composites")
        if not side_comps or any(sk not in side_comps for sk in side_pair):
            side_comps = {
                side_pair[0]: compute_side_composite_score(row, m, side_pair[0]),
                side_pair[1]: compute_side_composite_score(row, m, side_pair[1]),
            }
            m["side_composites"] = side_comps

        best_side = None
        best_info = None
        best_pre_ai = 0
        best_score = 0
        for sk in side_pair:
            info = side_comps.get(sk) or {}
            pre_val = info.get("pre_ai")
            if pre_val is None:
                pre_val = info.get("score")
            pre_int = int(pre_val or 0)
            sc_int = int(info.get("score") or pre_int)
            if pre_int >= sport_thresh and pre_int > 0:
                if (pre_int, sc_int) > (best_pre_ai, best_score):
                    best_side = sk
                    best_info = info
                    best_pre_ai = pre_int
                    best_score = sc_int

        if best_side and best_info is not None:
            plays.append({
                "market_key": m_key,
                "recommended_pick": best_side,
                "pre_ai_score": best_pre_ai,
                "composite_score": best_score,
                "threshold": int(sport_thresh),
                "win_pct": thresh_win_pct,
                "source_count": m_src,
                "is_home_only": bool(best_info.get("is_home_only", False)),
                "flipped_score": int(best_info.get("flipped_score") or 0),
                "combined_gap": m.get("combined_gap"),
            })

    def _market_sort_key(item):
        mk = item["market_key"]
        if sport in ("NHL", "HOCKEY", "MLB", "BASEBALL") or sport.startswith(("NHL", "MLB")):
            mkt_prio = {"moneyline": 0, "spread": 1, "total": 2}.get(mk, 3)
        elif sport in ("NFL", "CFB", "NCAAF", "CBB", "NCAAB") or sport.startswith(("NFL", "CFB", "NCAAF", "CBB", "NCAAB")):
            mkt_prio = {"spread": 0, "moneyline": 1, "total": 2}.get(mk, 3)
        else:
            mkt_prio = {"spread": 0, "moneyline": 0, "total": 1}.get(mk, 2)
        return (mkt_prio, -item["pre_ai_score"], -abs(float(item.get("combined_gap") or 0.0)))

    plays.sort(key=_market_sort_key)
    return plays


def fetch_betsy_ai_scores(rows, model_type="moe"):
    if not rows:
        return
    game_ids = [r["id"] for r in rows if r.get("id")]
    if not game_ids:
        return

    from sports.models import GameAnalysisSnapshot

    sport_by_gid = {
        r["id"]: (r.get("sport") or r.get("sport_prefix") or "").upper()
        for r in rows if r.get("id")
    }

    snapshots = (
        GameAnalysisSnapshot.objects.filter(sports_data_id__in=game_ids)
        .prefetch_related("attempts")
        .order_by("sports_data_id", "market", "-created_at")
    )

    latest_by_key = {}
    for snap in snapshots:
        key = (snap.sports_data_id, snap.market)
        if key not in latest_by_key:
            all_complete = [a for a in snap.attempts.all() if a.status == "complete" and a.score is not None]
            has_working_oss = any(a.provider in ("gpt_oss", "oss") for a in all_complete)
            sp_for_game = sport_by_gid.get(snap.sports_data_id, "")
            top3_r_list = get_top3_r_models_for_sport(sp_for_game)
            top3_model_names = [m[0] for m in top3_r_list[:3]]
            top3_providers = set(top3_model_names)
            if has_working_oss:
                # Never average Grok while GPT-OSS has a valid score
                top3_providers.discard("grok")
                top3_model_names = [m for m in top3_model_names if m != "grok"]
                if "gpt_oss" in top3_providers:
                    top3_providers.add("oss")
            else:
                # GPT-OSS stopped working / EOL: substitute Grok in GPT-OSS's slot
                if "gpt_oss" in top3_providers or "oss" in top3_providers:
                    top3_providers.discard("gpt_oss")
                    top3_providers.discard("oss")
                    top3_providers.add("grok")
                    top3_model_names = ["grok" if m in ("gpt_oss", "oss") else m for m in top3_model_names]

            if model_type and model_type not in ("moe", "all"):
                if model_type in ("oss", "gpt_oss"):
                    attempts = [a for a in all_complete if a.provider in ("gpt_oss", "oss")]
                else:
                    attempts = [a for a in all_complete if a.provider == model_type]
                fallback_pool = all_complete
            else:
                # Top-3 highest Pearson R correlated models for that sport
                attempts = [a for a in all_complete if a.provider in top3_providers]
                if not attempts:
                    allowed_fb = (
                        ("gemini", "openai", "gpt_oss", "oss", "claude")
                        if has_working_oss
                        else ("gemini", "openai", "grok", "claude")
                    )
                    attempts = [a for a in all_complete if a.provider in allowed_fb]
                fallback_pool = [a for a in all_complete if (a.provider != "grok" or not has_working_oss)]

            if attempts or fallback_pool:
                scores = [a.score for a in (attempts or fallback_pool)]
                avg_score = round(sum(scores) / len(scores), 1)
                max_single_att = max(fallback_pool, key=lambda x: float(x.score)) if fallback_pool else None
                min_single_att = min(fallback_pool, key=lambda x: float(x.score)) if fallback_pool else None
                latest_by_key[key] = {
                    "pick": snap.pick,
                    "score": avg_score,
                    "top3_models": top3_model_names,
                    "max_single_score": round(float(max_single_att.score), 1) if max_single_att else avg_score,
                    "max_single_provider": max_single_att.provider if max_single_att else "",
                    "min_single_score": round(float(min_single_att.score), 1) if min_single_att else avg_score,
                }

    for r in rows:
        gid = r.get("id")
        row_max_single = None
        for m in r.get("markets", []):
            mkey = m.get("key")
            if (gid, mkey) in latest_by_key:
                betsy_data = latest_by_key[(gid, mkey)]
                score = betsy_data["score"]
                orig_pick = betsy_data["pick"]
                m["betsy_ai_score"] = score
                m["betsy_eval_pick"] = orig_pick
                m["top3_ai_score"] = score
                m["top3_ai_models"] = betsy_data.get("top3_models")
                m["betsy_ai_model"] = model_type
                m["max_single_ai_score"] = betsy_data.get("max_single_score")
                m["max_single_ai_provider"] = betsy_data.get("max_single_provider")
                if score < 3.5:
                    m["min_fade_ai_score"] = score
                if m["max_single_ai_score"] is not None:
                    row_max_single = max(row_max_single or 0.0, float(m["max_single_ai_score"]))

                if score >= 7.0:
                    m["betsy_side"] = orig_pick
                elif score < 3.5:
                    m["betsy_side"] = get_opposite_side(orig_pick)
                else:
                    m.pop("betsy_side", None)
        if row_max_single is not None:
            r["max_single_ai_score"] = row_max_single
    attach_composite_scores(rows)


def apply_vsin_consensus(rows):
    """
    Computes VSiN consensus for non-prop picks for each market and attaches
    consensus highlighting data to row['markets'].
    """
    for r in rows:
        picks = r.get("vsin_picks", [])
        non_prop_picks = [p for p in picks if not p.get("is_prop")]

        away_team = r.get("away_team", "")
        home_team = r.get("home_team", "")

        market_sides = {
            "spread": [],
            "moneyline": [],
            "total": []
        }

        for p in non_prop_picks:
            mkey, side = categorize_vsin_pick(p.get("text") or p.get("raw_text"), away_team, home_team)
            if mkey in market_sides and side:
                market_sides[mkey].append((side, p.get("expert"), p.get("score")))

        for m in r.get("markets", []):
            mkey = m.get("key")
            picks_list = market_sides.get(mkey, [])
            if not picks_list:
                continue

            sides = [s[0] for s in picks_list]
            unique_sides = set(sides)

            # Compute average VSiN score if available
            scores = [s[2] for s in picks_list if s[2] is not None]
            if scores:
                m["vsin_ai_score"] = round(sum(scores) / len(scores), 1)

            if len(unique_sides) == 1:
                side = sides[0]
                count = len(picks_list)

                side_label = ""
                if side == "away":
                    side_label = f"{away_team} (Away)"
                elif side == "home":
                    side_label = f"{home_team} (Home)"
                elif side == "over":
                    side_label = "OVER"
                elif side == "under":
                    side_label = "UNDER"

                vsin_cons = {
                    "side": side,
                    "count": count,
                    "label": f"VSiN Consensus ({count}): {side_label}",
                    "agrees": True,
                }
                m["vsin_consensus"] = vsin_cons
                m["vsin_consensus_side"] = side
                m["vsin_consensus_label"] = vsin_cons["label"]
            else:
                count = len(picks_list)
                m["vsin_disagreement"] = True
                m["vsin_consensus_label"] = f"VSiN Disagreement ({count} picks)"


def attach_consensus(rows, user_predictions, count_lookup, active_filter=None, thresh=85, min_combined_side=100, min_tt=175, per_source_thresh=25.0, ai_thresh=7.8, min_sources=1, model_type="moe"):
    fetch_betsy_ai_scores(rows, model_type=model_type)

    pos_thresh, neg_thresh = parse_top_signal_threshold(thresh)
    thresh_val = pos_thresh

    try:
        min_side_val = float(min_combined_side)
    except (ValueError, TypeError):
        min_side_val = 100.0

    try:
        min_tt_val = float(min_tt)
    except (ValueError, TypeError):
        min_tt_val = 150.0

    try:
        per_source_val = float(per_source_thresh)
    except (ValueError, TypeError):
        per_source_val = 25.0

    try:
        ai_thresh_val = float(ai_thresh)
    except (ValueError, TypeError):
        ai_thresh_val = 7.8

    try:
        min_src = int(min_sources)
    except (ValueError, TypeError):
        min_src = 1

    def _to_vol_float(val):
        if val is None or val == "" or val == "-":
            return 0.0
        try:
            return float(str(val).replace("$", "").replace(",", "").strip())
        except (ValueError, TypeError):
            return 0.0

    for row in rows:
        markets = row.get("markets", [])
        has_vol_fields = any(
            k in row for k in ("raw_total_wagered_pk", "raw_wager_sum", "raw_total_wagered_jc", "volume_glow_class")
        )
        row_max_vol = max(
            _to_vol_float(row.get("raw_total_wagered_pk")),
            _to_vol_float(row.get("raw_wager_sum")),
            _to_vol_float(row.get("raw_total_wagered_jc")),
        )
        is_under_30k_volume = bool(has_vol_fields and row_max_vol < 30000.0)

        comb_eval = evaluate_combined_signal_game(
            row,
            min_combined_side=min_side_val,
            min_tt=min_tt_val,
            min_sources=min_src,
            min_individual_gap=thresh_val,
        )

        dt_eval = evaluate_decision_tree_game(
            row,
            ruleset="default",
            min_sources=min_src,
        )

        for market in markets:
            betsy_sc = market.get("betsy_ai_score")
            vsin_sc = market.get("vsin_ai_score")
            market["betsy_ai_score"] = betsy_sc
            market["vsin_ai_score"] = vsin_sc
            ai_sc_val = betsy_sc if betsy_sc is not None else vsin_sc
            market["ai_score"] = ai_sc_val

            if "side_composites" not in market:
                compute_market_composite_score(row, market)

            key = (row["id"], market["key"])
            prediction = user_predictions.get(key)
            counts = count_lookup.get(key, Counter())
            market["prediction"] = prediction.pick if prediction else ""
            market["consensus_label"] = consensus_label(counts)
            market["pick_options"] = pick_options_for_market(
                market["key"], row, market["sharp_pick"], market_obj=market
            )

            default_side = "over" if market["key"] == "total" else "home"
            ai_target_pick = (
                market.get("betsy_eval_pick")
                or market.get("betsy_side")
                or market.get("vsin_consensus_side")
                or market.get("sharp_pick")
                or market.get("best_composite_side")
                or default_side
            )
            market["ai_target_pick"] = ai_target_pick
            if ai_sc_val is not None:
                try:
                    f_ai_sc = float(ai_sc_val)
                    market["ai_box_has_score"] = True
                    market["ai_box_label"] = f"AI {f_ai_sc:.1f}"
                    if f_ai_sc >= 7.77:
                        market["ai_box_tier_class"] = "ai-box-elite"
                    elif f_ai_sc >= 7.0:
                        market["ai_box_tier_class"] = "ai-box-strong"
                    else:
                        market["ai_box_tier_class"] = "ai-box-scored"
                except (ValueError, TypeError):
                    market["ai_box_has_score"] = False
                    market["ai_box_label"] = "AI +"
                    market["ai_box_tier_class"] = "ai-box-empty"
            else:
                market["ai_box_has_score"] = False
                market["ai_box_label"] = "AI +"
                market["ai_box_tier_class"] = "ai-box-empty"

            vsin_side = market.get("vsin_consensus_side")
            betsy_side = market.get("betsy_side")
            winning_side = market.get("winning_side")
            gap = market.get("combined_gap")
            sharp_pick = market.get("sharp_pick")
            src_cnt = market.get("source_count", 0)
            m_key = market.get("key")

            # Check if this market is an active play in comb_eval["plays"]
            matching_comb_play = next(
                (p for p in comb_eval.get("plays", []) if p.get("market_key") == m_key),
                None
            ) if comb_eval.get("qualifies") else None

            # Check if this market is an active play in dt_eval["plays"]
            matching_dt_play = next(
                (p for p in dt_eval.get("plays", []) if p.get("market_key") == m_key),
                None
            ) if dt_eval.get("qualifies") else None

            if matching_dt_play:
                market["dt_leaf_id"] = matching_dt_play.get("leaf_id")
                market["dt_leaf_title"] = matching_dt_play.get("leaf_title")
                market["dt_leaf_badge"] = matching_dt_play.get("leaf_badge")
                if not market.get("combined_badge"):
                    market["combined_badge"] = matching_dt_play.get("badge_text")

            # Determine eval_side based on active filter
            eval_side = None
            if active_filter == "top_signal":
                if src_cnt >= min_src and gap is not None and sharp_pick:
                    f_gap = float(gap)
                    if f_gap >= pos_thresh or f_gap <= neg_thresh:
                        eval_side = sharp_pick
            elif active_filter == "combined":
                if matching_comb_play:
                    eval_side = matching_comb_play["recommended_pick"]
                    market["is_combined_chosen"] = True
                    market["combined_badge"] = matching_comb_play["badge_text"]
            elif active_filter == "decision_tree":
                if matching_dt_play:
                    eval_side = matching_dt_play["recommended_pick"]
                    market["is_combined_chosen"] = True
                    market["is_dt_chosen"] = True
                    market["dt_leaf_id"] = matching_dt_play.get("leaf_id")
                    market["dt_leaf_title"] = matching_dt_play.get("leaf_title")
                    market["dt_leaf_badge"] = matching_dt_play.get("leaf_badge")
                    market["combined_badge"] = matching_dt_play.get("badge_text")
                    for opt in market.get("pick_options", []):
                        if opt.get("value") == matching_dt_play["recommended_pick"]:
                            opt["is_combined_pick"] = True
                            opt["is_dt_pick"] = True
                            opt["icon_type"] = "decision_tree"
                            opt["dt_leaf_id"] = matching_dt_play.get("leaf_id")
            elif active_filter == "per_source":
                bv_m = evaluate_best_value_market(row, market, thresh=per_source_val, min_sources=min_src)
                if bv_m.get("qualifies"):
                    eval_side = bv_m.get("recommended_pick")
                    if not market.get("combined_badge") and bv_m.get("badge_text"):
                        market["combined_badge"] = bv_m.get("badge_text")
                elif src_cnt >= min_src and src_cnt >= 1 and gap is not None and sharp_pick:
                    req_gap = max(2, src_cnt) * per_source_val
                    if abs(float(gap)) >= req_gap and bv_m.get("lm_preserves_value", True):
                        eval_side = sharp_pick
            elif active_filter == "ai":
                if betsy_side and betsy_sc is not None and float(betsy_sc) > 0:
                    eval_side = betsy_side
                elif vsin_side and vsin_sc is not None and float(vsin_sc) > 0:
                    eval_side = vsin_side
            elif active_filter == "vsin":
                if vsin_side:
                    eval_side = vsin_side
            else:
                # Default priority: Top Signal -> AI >= 7.8 -> VSiN unanimous
                if src_cnt >= min_src and gap is not None and sharp_pick:
                    f_gap = float(gap)
                    if f_gap >= pos_thresh or f_gap <= neg_thresh:
                        eval_side = sharp_pick
                elif betsy_side and betsy_sc is not None and float(betsy_sc) >= ai_thresh_val:
                    eval_side = betsy_side
                elif vsin_side:
                    eval_side = vsin_side

            is_final_outcome = bool(winning_side or (active_filter in ("combined", "decision_tree") and (matching_comb_play or matching_dt_play) and ((matching_comb_play and matching_comb_play.get("outcome")) or (matching_dt_play and matching_dt_play.get("outcome")))))
            if is_final_outcome:
                # 1. VSiN Tally Status
                if vsin_side and winning_side:
                    if vsin_side == winning_side:
                        market["is_vsin_win"] = True
                    else:
                        market["is_vsin_loss"] = True

                # 2. Betsy AI Tally Status
                ai_tally_pick = None
                if betsy_side and betsy_sc is not None and (float(betsy_sc) > 0 if active_filter == "ai" else float(betsy_sc) >= ai_thresh_val):
                    ai_tally_pick = betsy_side
                elif vsin_side and vsin_sc is not None and (float(vsin_sc) > 0 if active_filter == "ai" else float(vsin_sc) >= ai_thresh_val):
                    ai_tally_pick = vsin_side
                if ai_tally_pick and winning_side:
                    if ai_tally_pick == winning_side:
                        market["is_betsy_win"] = True
                    else:
                        market["is_betsy_loss"] = True

                # 3. Gap Tally Status
                if gap is not None and sharp_pick and winning_side:
                    f_gap = float(gap)
                    if f_gap >= pos_thresh or f_gap <= neg_thresh:
                        if sharp_pick == winning_side:
                            market["is_gap75_win"] = True
                        else:
                            market["is_gap75_loss"] = True

                # Overall Card Highlighting based on evaluated pick
                # Do not use red squares (is_loss) for games under $30,000 volume
                if active_filter == "combined" and matching_comb_play:
                    p_outcome = matching_comb_play.get("outcome")
                    if p_outcome == "win":
                        market["is_win"] = True
                    elif p_outcome == "loss" and not is_under_30k_volume:
                        market["is_loss"] = True
                elif active_filter == "decision_tree" and matching_dt_play:
                    p_outcome = matching_dt_play.get("outcome")
                    if p_outcome == "win":
                        market["is_win"] = True
                    elif p_outcome == "loss" and not is_under_30k_volume:
                        market["is_loss"] = True
                elif eval_side and winning_side:
                    if eval_side == winning_side:
                        market["is_win"] = True
                        if eval_side == vsin_side:
                            market["is_vsin_win"] = True
                    elif not is_under_30k_volume:
                        market["is_loss"] = True
                    else:
                        for opt in market["pick_options"]:
                            if opt["value"] == winning_side:
                                opt["is_winning_option"] = True
                elif winning_side:
                    for opt in market["pick_options"]:
                        if opt["value"] == winning_side:
                            opt["is_winning_option"] = True

            side_comps = market.get("side_composites")
            if not side_comps:
                side_pair = ("under", "over") if m_key == "total" else ("away", "home")
                side_comps = {
                    side_pair[0]: compute_side_composite_score(row, market, side_pair[0]),
                    side_pair[1]: compute_side_composite_score(row, market, side_pair[1]),
                }
                market["side_composites"] = side_comps

            best_opt_val = None
            best_opt_score = -1
            for opt in market["pick_options"]:
                sc_info = side_comps.get(opt["value"])
                if sc_info and sc_info["score"] > best_opt_score:
                    best_opt_score = sc_info["score"]
                    best_opt_val = opt["value"]

            for opt in market["pick_options"]:
                val = opt["value"]
                sc_info = side_comps.get(val) or {}
                opt["b_score"] = sc_info.get("score", 0)
                opt["b_flipped_score"] = sc_info.get("flipped_score", 0)
                opt["b_is_home_only"] = sc_info.get("is_home_only", False)
                opt["b_tier_class"] = sc_info.get("tier_class", "comp-neutral")
                opt["b_tooltip"] = sc_info.get("tooltip", "")
                opt["has_b_green_outline"] = bool(
                    sc_info.get("clears_thresh")
                    or (val == best_opt_val and opt["b_score"] >= 36)
                )
                opt["is_live_covering"] = bool(row.get("is_live") and val == market.get("live_cover_side"))
                is_vsin = (val == vsin_side)
                is_betsy = (val == betsy_side)

                if is_vsin and is_betsy:
                    opt["is_combined_pick"] = True
                    opt["icon_type"] = "combined"
                elif is_betsy:
                    opt["is_betsy_pick"] = True
                    opt["icon_type"] = "betsy"
                elif is_vsin:
                    opt["is_vsin_consensus"] = True
                    opt["icon_type"] = "vsin"

        row["mobile_default_market"] = resolve_mobile_default_market(
            row,
            sort_key="per_source" if active_filter == "per_source" else "individual_gap",
            active_filter=active_filter,
            thresh=thresh,
        )

    balance_row_market_notes(rows)
    return rows


PUBLIC_SOURCE_MAP = {
    "dk": "Public Book 1",
    "DK": "Public Book 1",
    "draftkings": "Public Book 1",
    "DraftKings": "Public Book 1",
    "circa": "Sharp Book 1",
    "Circa": "Sharp Book 1",
    "pikkit": "Public Syndicate Data",
    "Pikkit": "Public Syndicate Data",
    "PK": "Public Syndicate Data",
    "mgm": "Public Book 3",
    "MGM": "Public Book 3",
    "sbd": "Small Stakes Book 1",
    "SBD": "Small Stakes Book 1",
    "pp": "Recreational Public Book 2",
    "PP": "Recreational Public Book 2",
    "playerprops": "Recreational Public Book 2",
    "PlayerProps": "Recreational Public Book 2",
    "Retail Sportsbook 2": "Recreational Public Book 2",
    "covers": "Contest Consensus",
    "Covers": "Contest Consensus",
    "action": "Public Consensus 1",
    "Action": "Public Consensus 1",
    "Action Network": "Public Consensus 1",
    "FanDuel": "Public Book 2",
    "FD": "Public Book 2",
    "SportsBettingDime": "Small Stakes Book 1",
    "Bovada": "Offshore Book 1",
}


def sanitize_public_book_text(text):
    """
    Replaces internal bookmaker names (PlayerProps, PP, DK, DraftKings, Pikkit, PK, Circa, MGM, SBD, Covers, FanDuel, Action)
    with their anonymized source labels everywhere in UI strings.
    """
    if not text or not isinstance(text, str):
        return text
    res = text
    for orig, repl in (
        ("DraftKings", "Public Book 1"),
        ("FanDuel", "Public Book 2"),
        ("BetMGM", "Public Book 3"),
        ("SportsBettingDime", "Small Stakes Book 1"),
        ("PlayerProps.ai", "Recreational Public Book 2"),
        ("PlayerProps", "Recreational Public Book 2"),
        ("Retail Sportsbook 2", "Recreational Public Book 2"),
        ("Pikkit", "Public Syndicate Data"),
        ("Circa Sports", "Sharp Book 1"),
        ("Circa", "Sharp Book 1"),
        ("SBD", "Small Stakes Book 1"),
        ("Covers.com", "Contest Consensus"),
        ("Covers", "Contest Consensus"),
        ("Action Network", "Public Consensus 1"),
        ("Action", "Public Consensus 1"),
        ("Bovada", "Offshore Book 1"),
        ("SofaScore", "Live Score Feed"),
    ):
        res = res.replace(orig, repl)
    res = re.sub(r'\bPP\b', 'Recreational Public Book 2', res)
    res = re.sub(r'(?<!\()\bPK\b(?!\))', 'Public Syndicate Data', res)
    res = re.sub(r'\bDK\b', 'Public Book 1', res)
    res = re.sub(r'\bFD\b', 'Public Book 2', res)
    res = re.sub(r'\bMGM\b', 'Public Book 3', res)
    return res


def scrub_book_names_on_row(row):
    """
    100% Book Scrub across all UI roles (including Admin & VIP):
    Anonymizes sportsbook labels on bars, pattern notes, DT badges, Watchdog missing-feed
    reasons, and tooltips while preserving VSiN picks, handle volume, and numeric health grades.
    """
    if not row:
        return row

    row["source_badges"] = [
        PUBLIC_SOURCE_MAP.get(b, sanitize_public_book_text(b))
        for b in (row.get("source_badges") or [])
    ]
    if row.get("missing_feed_reasons"):
        row["missing_feed_reasons"] = [
            sanitize_public_book_text(r) for r in row["missing_feed_reasons"]
        ]

    public_short_bar_map = {
        "Public Book 1": "Pub 1",
        "Public Book 2": "Pub 2",
        "Sharp Book 1": "Sharp 1",
        "Public Syndicate Data": "Syn 1",
        "Public Book 3": "Pub 3",
        "Small Stakes Book 1": "Stakes 1",
        "Recreational Public Book 2": "Rec 2",
        "Contest Consensus": "Contest",
        "Public Consensus 1": "Act 1",
    }
    for market in row.get("markets", []):
        if market.get("live_odds_book"):
            market["live_odds_book"] = sanitize_public_book_text(market["live_odds_book"])
        for src in market.get("sources", []):
            orig_lbl = src.get("label", "")
            new_lbl = PUBLIC_SOURCE_MAP.get(orig_lbl, sanitize_public_book_text(orig_lbl))
            src["label"] = new_lbl
            src["bar_label"] = public_short_bar_map.get(new_lbl, new_lbl)
            if src.get("table_label"):
                src["table_label"] = sanitize_public_book_text(src["table_label"])
            if src.get("cas_short_pct"):
                src["cas_full_str"] = f"{src['bar_label']} {src['cas_short_pct']}"
            if src.get("hover_title"):
                src["hover_title"] = sanitize_public_book_text(src["hover_title"])
            if src.get("picks_note"):
                src["picks_note"] = sanitize_public_book_text(src["picks_note"])
            orig_key = src.get("key", "")
            if orig_key in PUBLIC_SOURCE_MAP:
                src["key"] = PUBLIC_SOURCE_MAP[orig_key]

        for text_key in (
            "sharp_reason",
            "pattern_note",
            "pattern_title",
            "dt_leaf_title",
            "dt_leaf_badge",
            "combined_badge",
            "lm_box_tooltip",
            "lm_tooltip",
            "lm_big_note",
            "composite_tooltip",
        ):
            if market.get(text_key):
                market[text_key] = sanitize_public_book_text(market[text_key])

        for opt in market.get("pick_options", []):
            for tk in ("composite_tooltip", "b_tooltip"):
                if opt.get(tk):
                    opt[tk] = sanitize_public_book_text(opt[tk])

    return row


def sanitize_board_row_for_public(row):
    """
    Sanitizes a normalized board row for Free and Public-Paid users:
    - Replaces internal bookmaker source names with sanitized labels:
        DK -> Public Book 1
        Circa -> Sharp Book 1
        Pikkit -> Public Syndicate Data
        SBD -> Small Stakes Book 1
        PlayerProps -> Recreational Public Book 2
    - Clears source_badges to remove the left-corner source pill block.
    - Hides exact numeric health grades behind boundary categories:
        >= 90.0: Healthy (Green)
        80.0 - 89.9: Unhealthy (Yellow)
        < 80.0: Devastated (Red)
    - Sanitizes health difference text to avoid revealing raw numeric scores.
    - Hides VSiN counts, pills, and consensus indicators.
    """
    if not row:
        return row

    # 1. Remove left-corner source pills, missing-feed diagnostics, and syndicate volume pill
    row["source_badges"] = []
    row["missing_feed_reasons"] = []
    row["show_search_matching_btn"] = False
    row["total_wagered_pk"] = "-"
    row["num_bets_pk"] = "-"

    # 2. Hide VSiN data and internal bookmaker IDs on row level
    row["vsin_count"] = 0
    row["vsin_tooltip"] = ""
    row["vsin_picks"] = []
    row["vsin_side_picks"] = []
    row["vsin_total_picks"] = []
    row["vsin_side_picks_grouped"] = []
    row["vsin_total_picks_grouped"] = []
    row["vsin_picks_grouped"] = []
    row["vsin_has_overlap"] = False
    row["dk_id"] = None

    # 3. Categorize health scores without numeric exposure
    def _categorize_health_score(raw_val, existing_str=""):
        f_val = None
        if raw_val is not None:
            try:
                f_val = float(raw_val)
            except (ValueError, TypeError):
                pass
        if f_val is None and existing_str:
            try:
                f_val = float(str(existing_str).replace("+", "").strip())
            except (ValueError, TypeError):
                pass

        if f_val is None:
            return None, "", "", ""

        if f_val >= 90.0:
            return (
                "Healthy",
                "health-green",
                "background: rgba(34, 197, 94, 0.22); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.5); font-weight: 800; font-size: 11px; padding: 1px 6px; margin-right: 6px; border-radius: 4px; display: inline-block; vertical-align: middle;",
                "Team Health: Healthy (Minimal Roster Impact)"
            )
        elif f_val >= 80.0:
            return (
                "Unhealthy",
                "health-yellow",
                "background: rgba(234, 179, 8, 0.22); color: #facc15; border: 1px solid rgba(234, 179, 8, 0.5); font-weight: 800; font-size: 11px; padding: 1px 6px; margin-right: 6px; border-radius: 4px; display: inline-block; vertical-align: middle;",
                "Team Health: Unhealthy (Notable Injury Compromise)"
            )
        else:
            return (
                "Devastated",
                "health-red",
                "background: rgba(239, 68, 68, 0.22); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.5); font-weight: 800; font-size: 11px; padding: 1px 6px; margin-right: 6px; border-radius: 4px; display: inline-block; vertical-align: middle;",
                "Team Health: Devastated (Key Starter / Spine Injuries)"
            )

    if row.get("away_health_score"):
        cat_str, cat_cls, cat_sty, cat_ttl = _categorize_health_score(row.get("raw_away_health_score"), row.get("away_health_score"))
        row["away_health_score"] = cat_str
        row["away_health_class"] = cat_cls
        row["away_health_style"] = cat_sty
        row["away_health_title"] = cat_ttl

    if row.get("home_health_score"):
        cat_str, cat_cls, cat_sty, cat_ttl = _categorize_health_score(row.get("raw_home_health_score"), row.get("home_health_score"))
        row["home_health_score"] = cat_str
        row["home_health_class"] = cat_cls
        row["home_health_style"] = cat_sty
        row["home_health_title"] = cat_ttl

    # Sanitize health grade gap
    if row.get("health_lead_team"):
        lead_team = row["health_lead_team"]
        row["health_gap_delta"] = f"Advantage ({lead_team})"
        row["health_gap_label"] = f"Health Advantage ({lead_team})"
        row["health_gap_tooltip"] = f"Health Edge: {lead_team} roster continuity advantage"
    elif row.get("health_gap_delta") and "(" in str(row.get("health_gap_delta")):
        m = re.search(r'\((.*?)\)', str(row["health_gap_delta"]))
        team_str = m.group(1) if m else ""
        row["health_gap_delta"] = f"Advantage ({team_str})" if team_str else "Advantage"
        row["health_gap_label"] = f"Health Advantage ({team_str})" if team_str else "Health Advantage"
        row["health_gap_tooltip"] = f"Health Edge: {team_str} roster continuity advantage" if team_str else "Health Edge"

    # 4. Scrub all sportsbook names + hide VSiN icons/flags for public users
    scrub_book_names_on_row(row)
    for market in row.get("markets", []):
        for src in market.get("sources", []):
            src["picks_note"] = ""
        for opt in market.get("pick_options", []):
            if opt.get("icon_type") == "vsin":
                opt["icon_type"] = None
            opt["is_vsin_consensus"] = False
        market["vsin_ai_score"] = None
        if "VSiN" in market.get("consensus_label", ""):
            market["consensus_label"] = "Consensus"

    return row


def find_similar_pattern_cards(sports_data_id: int, market_key: str, top_n: int = 12, is_public_paid: bool = False):
    """
    Loads the target game's board card for `market_key` ('spread', 'moneyline', 'total'),
    identifies its `pattern_key` archetype, scans settled historical games in the same sport,
    computes the empirical W-L-P & ROI across matching archetype cards, and returns the
    Top-N most visually & quantitatively similar historical `.market-card` objects.
    """
    import math

    mkt_key = str(market_key or "spread").strip().lower()
    if mkt_key not in ("spread", "moneyline", "total"):
        mkt_key = "spread"
    spec = next((s for s in MARKET_SPECS if s["key"] == mkt_key), MARKET_SPECS[0])

    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM sports.data WHERE id = %s", [sports_data_id])
        row_tuple = cursor.fetchone()
        if not row_tuple:
            return None
        cols = [col[0] for col in cursor.description]
        target_raw = dict(zip(cols, row_tuple))

    available_cols = set(cols)
    target_row = normalize_board_row(target_raw)
    attach_consensus([target_row], {}, {})
    # Force show_pattern_note=True on the pinned Original Card so the user sees the full comment
    target_market = next((m for m in target_row["markets"] if m["key"] == mkt_key), target_row["markets"][0])
    target_market["show_pattern_note"] = True

    target_pkey = target_market.get("pattern_key") or "directional_lean"
    target_pside = target_market.get("pattern_side") or target_market.get("sharp_pick")
    sport_raw = str(target_raw.get("sport") or "").strip().upper()
    sp3 = sport_raw[:3] or "CFB"

    sfx = "_ml" if mkt_key == "moneyline" else ("_t" if mkt_key == "total" else "")
    split_check_cols = [
        c for c in (
            f"tickets_circa{sfx}",
            f"tickets_dk{sfx}",
            f"tickets_pk{sfx}",
            f"tickets_covers{sfx}",
            f"tickets_a{sfx}",
            f"tickets_pp{sfx}",
            f"tickets_sbd{sfx}",
        )
        if c in available_cols
    ]
    split_nonnull_sql = (
        " AND (" + " OR ".join(f"{c} IS NOT NULL" for c in split_check_cols) + ")"
        if split_check_cols
        else ""
    )

    candidate_by_id = {}
    with connection.cursor() as cursor:
        base_sql = (
            "SELECT * FROM sports.data "
            "WHERE id != %s AND is_final IS TRUE "
            "AND home_score IS NOT NULL AND away_score IS NOT NULL "
            "AND UPPER(COALESCE(sport, '')) LIKE %s"
            f"{split_nonnull_sql} "
        )
        # 1. Recent settled games in same sport
        cursor.execute(base_sql + "ORDER BY date DESC LIMIT 500", [sports_data_id, f"{sp3}%"])
        c_cols = [c[0] for c in cursor.description]
        for r in cursor.fetchall():
            d = dict(zip(c_cols, r))
            candidate_by_id[d["id"]] = d

        # 2. Targeted archetype boost query so rarer walls/chalk have deep historical coverage
        extra_clause = ""
        t_circa = f"tickets_circa{sfx}"
        c_circa = f"cash_circa{sfx}"
        if target_pkey in ("circa_sharp_wall", "sharp_tug_of_war") and t_circa in available_cols and c_circa in available_cols:
            extra_clause = f"AND {t_circa} IS NOT NULL AND {c_circa} IS NOT NULL AND ABS({c_circa} - {t_circa}) >= 20 "
        elif target_pkey == "cbb_150_under" and "line_total_dk" in available_cols:
            extra_clause = "AND COALESCE(close_total_pk, line_total_dk, 0) >= 149 "
        elif target_pkey == "heavy_ml_chalk" and "line_moneyline_dk" in available_cols:
            extra_clause = "AND ABS(COALESCE(close_ml_pk, line_moneyline_dk, 0)) >= 380 "

        if extra_clause:
            cursor.execute(base_sql + extra_clause + "ORDER BY date DESC LIMIT 350", [sports_data_id, f"{sp3}%"])
            c_cols2 = [c[0] for c in cursor.description]
            for r in cursor.fetchall():
                d = dict(zip(c_cols2, r))
                candidate_by_id.setdefault(d["id"], d)

    def _extract_features(m_obj: dict, flip_sign: bool = False) -> dict:
        sgn = -1.0 if flip_sign else 1.0
        gaps_by_book = {}
        for s in (m_obj.get("sources") or []):
            if s.get("key") and s.get("gap") is not None:
                gaps_by_book[s["key"]] = float(s["gap"]) * sgn
        cg = float(m_obj.get("combined_gap") or 0.0) * sgn
        ag = float(m_obj.get("avg_gap") or 0.0) * sgn
        lm_v = float(m_obj["lm_pct"]) * sgn if m_obj.get("lm_pct") is not None else None
        # Oriented retail ticket % on right side (Home / Over = 0..100)
        pub_pct = m_obj.get("retail_pub_pct")
        pub_side = m_obj.get("retail_pub_side")
        if pub_pct is not None:
            right_tix = float(pub_pct) if pub_side == "right" else (100.0 - float(pub_pct))
            if flip_sign:
                right_tix = 100.0 - right_tix
        else:
            right_tix = 50.0
        line_f = None
        if m_obj.get("line") is not None:
            try:
                line_f = abs(float(m_obj["line"]))
            except (ValueError, TypeError):
                line_f = None
        return {
            "cg": cg,
            "ag": ag,
            "books": gaps_by_book,
            "right_tix": right_tix,
            "lm": lm_v,
            "line_abs": line_f,
            "src_cnt": int(m_obj.get("source_count") or 0),
        }

    t_feat = _extract_features(target_market, flip_sign=False)
    book_weights = {
        "circa": 2.6,
        "dk": 1.6,
        "pikkit": 1.6,
        "covers": 1.1,
        "action": 1.1,
        "pp": 0.9,
        "sbd": 0.9,
        "mgm": 1.0,
    }
    line_scale = 15.0 if mkt_key == "total" else (160.0 if mkt_key == "moneyline" else 5.5)

    scored_candidates = []
    cohort_wins = 0
    cohort_losses = 0
    cohort_pushes = 0
    cohort_total = 0
    cohort_ot_reg_saves = 0

    for cid, cand_raw in candidate_by_id.items():
        cand_m = build_market(cand_raw, spec)
        if cand_m["source_count"] == 0 and target_pkey != "splits_pending":
            continue
        cand_pkey = cand_m.get("pattern_key") or "directional_lean"
        cand_pside = cand_m.get("pattern_side") or cand_m.get("sharp_pick")

        if mkt_key == "total":
            exact_archetype = (cand_pkey == target_pkey and (not target_pside or cand_pside == target_pside))
            tier = 0 if exact_archetype else 2
            flip = False
        else:
            if cand_pkey == target_pkey:
                same_side = (not target_pside) or (cand_pside == target_pside)
                tier = 0 if same_side else 1
                exact_archetype = True
                flip = not same_side
            else:
                exact_archetype = False
                same_side = (not target_pside) or (cand_pside == target_pside)
                tier = 2
                flip = not same_side

        eval_pick = cand_pside or target_pside
        graded_win_side = grade_market_outcome(cand_raw, mkt_key, cand_m.get("line"), pick=eval_pick)
        outcome_lbl = "PUSH"
        if graded_win_side and eval_pick:
            if graded_win_side.lower() == "push":
                outcome_lbl = "PUSH"
            elif graded_win_side.lower() == eval_pick.lower():
                outcome_lbl = "WIN"
            else:
                outcome_lbl = "LOSS"

        if exact_archetype and graded_win_side and eval_pick:
            cohort_total += 1
            if outcome_lbl == "WIN":
                cohort_wins += 1
                if (
                    mkt_key == "total"
                    and eval_pick == "under"
                    and cand_raw.get("is_overtime")
                    and cand_m.get("line") is not None
                ):
                    try:
                        full_sum = float(cand_raw["away_score"]) + float(cand_raw["home_score"])
                        if full_sum > float(cand_m["line"]):
                            cohort_ot_reg_saves += 1
                    except Exception:
                        pass
            elif outcome_lbl == "LOSS":
                cohort_losses += 1
            else:
                cohort_pushes += 1

        c_feat = _extract_features(cand_m, flip_sign=flip)
        w_sum = 0.0
        d_sum = 0.0

        # Combined & avg gap similarity
        d_sum += 2.2 * min(4.0, abs(t_feat["cg"] - c_feat["cg"]) / 24.0)
        w_sum += 2.2
        d_sum += 1.8 * min(4.0, abs(t_feat["ag"] - c_feat["ag"]) / 8.0)
        w_sum += 1.8

        # Per-book bar alignment
        all_books = set(t_feat["books"].keys()) | set(c_feat["books"].keys())
        for bk in all_books:
            bw = book_weights.get(bk, 1.0)
            if bk in t_feat["books"] and bk in c_feat["books"]:
                d_sum += bw * min(4.0, abs(t_feat["books"][bk] - c_feat["books"][bk]) / 14.0)
                w_sum += bw
            else:
                d_sum += (bw * 0.35) * 1.15
                w_sum += (bw * 0.35)

        # Retail ticket % similarity
        d_sum += 1.3 * min(4.0, abs(t_feat["right_tix"] - c_feat["right_tix"]) / 12.0)
        w_sum += 1.3

        # Line magnitude similarity
        if t_feat["line_abs"] is not None and c_feat["line_abs"] is not None:
            d_sum += 1.1 * min(4.0, abs(t_feat["line_abs"] - c_feat["line_abs"]) / line_scale)
            w_sum += 1.1

        # Line movement / RLM similarity
        if t_feat["lm"] is not None and c_feat["lm"] is not None:
            d_sum += 0.8 * min(4.0, abs(t_feat["lm"] - c_feat["lm"]) / 8.0)
            w_sum += 0.8

        norm_dist = (d_sum / w_sum) if w_sum > 0 else 2.0
        # Slight penalty when mirrored venue so visually identical left/right bar orientation ranks first
        if flip:
            norm_dist += 0.12
        sim_pct = round(max(42.0, min(99.4, 100.0 * math.exp(-0.52 * norm_dist))), 1)

        scored_candidates.append({
            "tier": tier,
            "dist": norm_dist,
            "sim_pct": sim_pct,
            "exact_archetype": exact_archetype,
            "same_visual_side": not flip,
            "eval_pick": eval_pick,
            "outcome": outcome_lbl,
            "raw": cand_raw,
        })

    scored_candidates.sort(key=lambda x: (x["tier"], x["dist"]))
    exact_matches = [c for c in scored_candidates if c["exact_archetype"]]
    if len(exact_matches) >= min(6, top_n):
        chosen = exact_matches[:top_n]
    else:
        chosen = scored_candidates[:top_n]

    top_comp_cards = []
    top_wins = 0
    top_losses = 0
    top_pushes = 0

    for item in chosen:
        c_raw = item["raw"]
        c_row = normalize_board_row(c_raw)
        attach_consensus([c_row], {}, {})
        if is_public_paid:
            sanitize_board_row_for_public(c_row)
        c_mkt = next((m for m in c_row["markets"] if m["key"] == mkt_key), c_row["markets"][0])
        c_mkt["show_pattern_note"] = True

        ep = item["eval_pick"]
        if ep == "away":
            pick_lbl = f"{c_row['away_team']}"
        elif ep == "home":
            pick_lbl = f"{c_row['home_team']}"
        elif ep in ("over", "under"):
            pick_lbl = f"{ep.title()} {c_mkt.get('line_label') or ''}".strip()
        else:
            pick_lbl = c_mkt.get("sharp_pick_label") or "Pattern Side"

        a_sc = c_row.get("away_score")
        h_sc = c_row.get("home_score")
        score_str = f"{c_row['away_team']} {a_sc} – {c_row['home_team']} {h_sc}" if (a_sc is not None and h_sc is not None) else ""
        reg_note = ""
        if c_raw.get("home_reg_score") is not None and c_raw.get("away_reg_score") is not None and c_raw.get("is_overtime"):
            reg_note = f"Reg {int(c_raw['away_reg_score'])}-{int(c_raw['home_reg_score'])} (OT)"

        out_lbl = item["outcome"]
        if out_lbl == "WIN":
            top_wins += 1
        elif out_lbl == "LOSS":
            top_losses += 1
        else:
            top_pushes += 1

        top_comp_cards.append({
            "row": c_row,
            "market": c_mkt,
            "similarity_pct": item["sim_pct"],
            "exact_archetype": item["exact_archetype"],
            "same_visual_side": item["same_visual_side"],
            "graded_pick_side": ep,
            "graded_pick_label": pick_lbl,
            "outcome": out_lbl,
            "score_summary": score_str,
            "reg_note": reg_note,
        })

    if is_public_paid:
        sanitize_board_row_for_public(target_row)
    target_market = next((m for m in target_row["markets"] if m["key"] == mkt_key), target_row["markets"][0])
    target_market["show_pattern_note"] = True

    decided = cohort_wins + cohort_losses
    win_pct = round(100.0 * cohort_wins / decided, 1) if decided > 0 else None
    net_units = round((cohort_wins * (100.0 / 110.0)) - cohort_losses, 2) if decided > 0 else 0.0
    roi_pct = round(100.0 * net_units / decided, 1) if decided > 0 else None

    top_decided = top_wins + top_losses
    top_win_pct = round(100.0 * top_wins / top_decided, 1) if top_decided > 0 else None

    return {
        "target_row": target_row,
        "target_market": target_market,
        "market_key": mkt_key,
        "pattern_key": target_pkey,
        "pattern_title": target_market.get("pattern_title") or "Market Microstructure Pattern",
        "pattern_note": target_market.get("pattern_note") or "",
        "similar_cards": top_comp_cards,
        "cohort_stats": {
            "total_games": cohort_total,
            "wins": cohort_wins,
            "losses": cohort_losses,
            "pushes": cohort_pushes,
            "win_pct": win_pct,
            "net_units": net_units,
            "roi_pct": roi_pct,
            "ot_reg_saves": cohort_ot_reg_saves,
            "top_wins": top_wins,
            "top_losses": top_losses,
            "top_pushes": top_pushes,
            "top_win_pct": top_win_pct,
            "top_count": len(top_comp_cards),
        },
    }
