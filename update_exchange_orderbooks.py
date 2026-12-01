#!/usr/bin/env python3
"""
update_exchange_orderbooks.py

Lightweight, non-replicated pre-game (`2h -> T-0`) multi-exchange orderbook
microstructure + sharp sportsbook (Pinnacle, bet365, FanDuel, DraftKings,
Action Opener, Circa Sports) tracker and cross-market diffing grader.

Records ALL games in the `2h -> T-0` pre-game window (default `--min-cash-usd 0`
so full `2h -> T-0` trajectories are captured and sliced by volume tier — e.g.
`$50k / $100k / $250k+` — at grading time).

Sources Tracked:
  Exchanges (5 biggest unauthenticated orderbooks):
    1. Kalshi     (kl) - US CFTC-regulated prediction exchange
    2. Polymarket (pm) - Global crypto CLOB prediction exchange
    3. Matchbook  (mb) - Global sharp Back/Lay exchange (+ exact per-runner matched USD volume)
    4. Smarkets   (sm) - UK/EU Back/Lay exchange
    5. Novig      (nv) - US P2P sports exchange (+ individual orderId counts)

  Sharp & Benchmark Sportsbooks (100% unauthenticated REST + local DB ticks):
    1. Pinnacle   (pinnacle) - Direct Arcadia Guest API (ML/Spread/Total + exact No-Vig prob + maxRiskStake limit)
    2. bet365     (bet365)   - Action Network book_id=79 (global sharp soccer/tennis/US market-maker)
    3. FanDuel    (fanduel)  - Action Network book_id=69 (sharpest US retail book)
    4. DraftKings (draftkings) - Action Network book_id=68 (retail anchor)
    5. Opener     (open)     - Action Network book_id=30 (opening line benchmark)
    6. Circa      (circa)    - Local `sports.data` Circa handle/ticket ticks (for 2h->T0 Circa velocity)

Storage (ZERO Lightsail Replication Impact):
  Writes EXCLUSIVELY to Mac Studio's local non-replicated `research` schema:
    * `research.exchange_pregame_snapshots`  (15m exchange orderbook time-series, 2h -> T-0)
    * `research.sharp_book_snapshots`        (15m Pinnacle/bet365/FD/DK/Open/Circa time-series, 2h -> T-0)
    * `research.exchange_pregame_summary`    (1-row-per-(game, market) rollup with T-0 closes,
                                              2h->T0 velocity deltas, cross-exchange diffs, and
                                              Exchange vs. Pinnacle/bet365/Circa/DK diffs)

Usage:
    python update_exchange_orderbooks.py                           # Standard 2h->T0 poll (all volumes)
    python update_exchange_orderbooks.py --window-minutes 1440     # Test scan over next 24h
    python update_exchange_orderbooks.py --grade                   # Grade all tiers (All, >=$50k, >=$100k, >=$250k)
    python update_exchange_orderbooks.py --grade --min-cash-usd 100000
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import socket
import sys
import time
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

import psycopg2
import requests
from requests.adapters import HTTPAdapter
import urllib3.util.connection

# Force IPv4 to avoid macOS IPv6 TLS handshake timeouts against exchange/book APIs
urllib3.util.connection.allowed_gai_family = lambda: socket.AF_INET

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))


def _load_dotenv() -> None:
    for fname in (".env.local", ".env", "env.txt"):
        p = REPO_DIR / fname
        if not p.is_file():
            continue
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    os.environ.setdefault(k, v)
        except Exception:
            pass


_load_dotenv()

from kickoff_cutoff import is_kicked_off_py  # noqa: E402
from update_covers import CoversTeamResolver, norm_alnum_team  # noqa: E402

NY_TZ = ZoneInfo("America/New_York")
UTC_TZ = ZoneInfo("UTC")

DB_DSN = os.environ.get(
    "SPORTS_DB_DSN",
    "dbname='sports' user='postgres' host='localhost' port='5432'",
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

AN_HEADERS = {
    **HEADERS,
    "Origin": "https://www.actionnetwork.com",
    "Referer": "https://www.actionnetwork.com/",
}

MIN_VALID_PRICE = 0.025        # Ignore 1c-2c stub orders
NEAR_TOUCH_BAND = 0.12         # Resting bids within 12c of best bid
DECAY_LAMBDA = 18.0            # Exponential distance decay exp(-18 * (best_bid - p))
GBP_TO_USD_APPROX = 1.27       # Approximate GBP->USD for Smarkets liquidity weighting
SNAPSHOT_MIN_GAP_SEC = 540     # Minimum 9m between appended time-series rows

_HTTP_SESSION = requests.Session()
_HTTP_ADAPTER = HTTPAdapter(pool_connections=28, pool_maxsize=28)
_HTTP_SESSION.mount("https://", _HTTP_ADAPTER)
_HTTP_SESSION.mount("http://", _HTTP_ADAPTER)


def _get_json(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 6.0,
    retries: int = 2,
) -> Optional[Any]:
    hdrs = headers or HEADERS
    for attempt in range(retries):
        try:
            resp = _HTTP_SESSION.get(url, params=params, headers=hdrs, timeout=timeout)
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (429, 502, 503, 504) and attempt + 1 < retries:
                time.sleep(0.25 * (attempt + 1))
                continue
            return None
        except Exception:
            if attempt + 1 < retries:
                time.sleep(0.20 * (attempt + 1))
    return None


def american_to_raw_prob(odds: Any) -> Optional[float]:
    try:
        o = float(odds)
        if o == 0 or abs(o) < 100:
            return None
        if o < 0:
            return (-o) / ((-o) + 100.0)
        return 100.0 / (o + 100.0)
    except Exception:
        return None


def devig_two_way(odds_away: Any, odds_home: Any, odds_draw: Any = None) -> Tuple[Optional[float], Optional[float]]:
    """
    Computes exact multiplicative no-vig probability for Away (or Over) on a 2-way scale
    (matching exchange 2-way normalized mid_prob_away) and total market vig in cents.
    """
    pa = american_to_raw_prob(odds_away)
    ph = american_to_raw_prob(odds_home)
    if pa is None or ph is None or (pa + ph) <= 0:
        return None, None
    pd = american_to_raw_prob(odds_draw) if odds_draw is not None else 0.0
    novig_away_2way = pa / (pa + ph)
    vig_cents = round(((pa + ph + (pd or 0.0)) - 1.0) * 100.0, 2)
    return round(novig_away_2way, 4), vig_cents


# ==============================================================================
# 1. Non-Replicated PostgreSQL Schema (`research.*`)
# ==============================================================================

def get_db_connection():
    for dsn in (
        DB_DSN,
        "dbname='sports' user='postgres' host='localhost' port='5432'",
        "dbname='sports' user='joe' host='localhost' port='5432'",
    ):
        if not dsn:
            continue
        try:
            conn = psycopg2.connect(dsn)
            conn.autocommit = True
            return conn
        except Exception:
            continue
    raise RuntimeError("Could not connect to local PostgreSQL sports database.")


def ensure_research_tables(conn) -> None:
    """
    Creates/migrates the dedicated non-replicated `research` schema tables:
      - research.exchange_pregame_snapshots
      - research.sharp_book_snapshots
      - research.exchange_pregame_summary
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE SCHEMA IF NOT EXISTS research;

            CREATE TABLE IF NOT EXISTS research.exchange_pregame_snapshots (
                id SERIAL PRIMARY KEY,
                game_id INTEGER REFERENCES sports.data(id) ON DELETE SET NULL,
                tennis_game_id INTEGER,
                board_table VARCHAR(16) NOT NULL DEFAULT 'data',
                board_game_id INTEGER NOT NULL,
                sport VARCHAR(16) NOT NULL,
                league VARCHAR(64),
                game_date TIMESTAMP WITHOUT TIME ZONE NOT NULL,
                away_team TEXT NOT NULL,
                home_team TEXT NOT NULL,
                exchange VARCHAR(24) NOT NULL,
                market_type VARCHAR(16) NOT NULL,
                captured_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                mins_to_kickoff INTEGER NOT NULL,
                line NUMERIC(8,2),
                bid_away NUMERIC(6,4),
                ask_away NUMERIC(6,4),
                mid_prob_away NUMERIC(6,4),
                microprice_away NUMERIC(6,4),
                bid_ask_spread_cents NUMERIC(6,2),
                microprice_edge_cents NUMERIC(6,3),
                near_bid_usd_away NUMERIC(14,2),
                near_bid_usd_home NUMERIC(14,2),
                total_book_usd NUMERIC(14,2),
                volume_usd NUMERIC(14,2),
                cash_total_usd NUMERIC(14,2),
                matched_vol_pct_away INTEGER,
                cash_pct_away INTEGER,
                raw_usd_pct_away INTEGER,
                orders_pct_away INTEGER,
                cash_minus_orders_away INTEGER,
                depth_vs_prob_diff_away NUMERIC(6,2),
                bigger_cash_side VARCHAR(16),
                cash_signal_strength NUMERIC(6,2)
            );

            CREATE INDEX IF NOT EXISTS idx_res_ex_snap_lookup
                ON research.exchange_pregame_snapshots(board_table, board_game_id, market_type, exchange, captured_at DESC);
            CREATE INDEX IF NOT EXISTS idx_res_ex_snap_game_id
                ON research.exchange_pregame_snapshots(game_id);
            CREATE INDEX IF NOT EXISTS idx_res_ex_snap_date_sport
                ON research.exchange_pregame_snapshots(game_date, sport);

            CREATE TABLE IF NOT EXISTS research.sharp_book_snapshots (
                id SERIAL PRIMARY KEY,
                game_id INTEGER REFERENCES sports.data(id) ON DELETE SET NULL,
                tennis_game_id INTEGER,
                board_table VARCHAR(16) NOT NULL DEFAULT 'data',
                board_game_id INTEGER NOT NULL,
                sport VARCHAR(16) NOT NULL,
                league VARCHAR(64),
                game_date TIMESTAMP WITHOUT TIME ZONE NOT NULL,
                away_team TEXT NOT NULL,
                home_team TEXT NOT NULL,
                book VARCHAR(24) NOT NULL,
                market_type VARCHAR(16) NOT NULL,
                captured_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                mins_to_kickoff INTEGER NOT NULL,
                line NUMERIC(8,2),
                odds_away INTEGER,
                odds_home INTEGER,
                odds_draw INTEGER,
                novig_prob_away NUMERIC(6,4),
                vig_cents NUMERIC(6,2),
                max_limit_usd NUMERIC(14,2),
                cash_pct_away INTEGER,
                tickets_pct_away INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_res_sb_snap_lookup
                ON research.sharp_book_snapshots(board_table, board_game_id, market_type, book, captured_at DESC);
            CREATE INDEX IF NOT EXISTS idx_res_sb_snap_game_id
                ON research.sharp_book_snapshots(game_id);
            CREATE INDEX IF NOT EXISTS idx_res_sb_snap_date_sport
                ON research.sharp_book_snapshots(game_date, sport);

            CREATE TABLE IF NOT EXISTS research.exchange_pregame_summary (
                id SERIAL PRIMARY KEY,
                game_id INTEGER REFERENCES sports.data(id) ON DELETE SET NULL,
                tennis_game_id INTEGER,
                board_table VARCHAR(16) NOT NULL DEFAULT 'data',
                board_game_id INTEGER NOT NULL,
                sport VARCHAR(16) NOT NULL,
                game_date TIMESTAMP WITHOUT TIME ZONE NOT NULL,
                away_team TEXT NOT NULL,
                home_team TEXT NOT NULL,
                market_type VARCHAR(16) NOT NULL,
                line NUMERIC(8,2),

                total_exchange_cash_usd NUMERIC(14,2),
                max_single_exchange_cash_usd NUMERIC(14,2),
                exchange_count INTEGER DEFAULT 0,
                snapshot_count INTEGER DEFAULT 0,
                first_mins_to_kickoff INTEGER,
                last_mins_to_kickoff INTEGER,

                -- Kalshi (kl)
                cash_kl INTEGER, diff_kl INTEGER, prob_kl NUMERIC(6,4), spread_kl NUMERIC(6,2),
                cash_usd_kl NUMERIC(14,2), delta_cash_kl_2h INTEGER,
                -- Polymarket (pm)
                cash_pm INTEGER, diff_pm INTEGER, prob_pm NUMERIC(6,4), spread_pm NUMERIC(6,2),
                cash_usd_pm NUMERIC(14,2), delta_cash_pm_2h INTEGER,
                -- Matchbook (mb)
                cash_mb INTEGER, matched_pct_mb INTEGER, prob_mb NUMERIC(6,4), spread_mb NUMERIC(6,2),
                cash_usd_mb NUMERIC(14,2), delta_cash_mb_2h INTEGER,
                -- Smarkets (sm)
                cash_sm INTEGER, prob_sm NUMERIC(6,4), spread_sm NUMERIC(6,2),
                cash_usd_sm NUMERIC(14,2), delta_cash_sm_2h INTEGER,
                -- Novig (nv)
                cash_nv INTEGER, diff_nv INTEGER, prob_nv NUMERIC(6,4), spread_nv NUMERIC(6,2),
                cash_usd_nv NUMERIC(14,2), delta_cash_nv_2h INTEGER,
                -- ProphetX (px)
                cash_px INTEGER, prob_px NUMERIC(6,4), cash_usd_px NUMERIC(14,2),

                -- Multi-exchange consensus & 2h -> T-0 velocity
                consensus_cash_away INTEGER,
                consensus_diff_away INTEGER,
                consensus_prob_away NUMERIC(6,4),
                consensus_bigger_side VARCHAR(16),
                first_consensus_cash_away INTEGER,
                first_consensus_prob_away NUMERIC(6,4),
                delta_cash_2h_to_t0 INTEGER,
                delta_prob_2h_to_t0_cents NUMERIC(6,2),

                -- Cross-exchange diffing signals
                diff_kl_minus_pm_cash INTEGER,
                diff_kl_minus_pm_prob_cents NUMERIC(6,2),
                diff_kl_minus_mb_cash INTEGER,
                diff_pm_minus_mb_cash INTEGER,
                diff_kl_minus_nv_cash INTEGER,
                us_cash_away INTEGER,
                global_cash_away INTEGER,
                diff_global_minus_us_cash INTEGER,
                diff_global_minus_us_prob_cents NUMERIC(6,2),
                max_exchange_cash_spread INTEGER,
                all_exchanges_agree BOOLEAN DEFAULT FALSE,

                updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (board_table, board_game_id, market_type)
            );

            ALTER TABLE research.exchange_pregame_summary
                ADD COLUMN IF NOT EXISTS pin_line NUMERIC(8,2),
                ADD COLUMN IF NOT EXISTS pin_odds_away INTEGER,
                ADD COLUMN IF NOT EXISTS pin_odds_home INTEGER,
                ADD COLUMN IF NOT EXISTS pin_novig_prob_away NUMERIC(6,4),
                ADD COLUMN IF NOT EXISTS pin_vig_cents NUMERIC(6,2),
                ADD COLUMN IF NOT EXISTS pin_max_limit_usd NUMERIC(14,2),
                ADD COLUMN IF NOT EXISTS delta_pin_prob_2h_cents NUMERIC(6,2),
                ADD COLUMN IF NOT EXISTS delta_pin_line_2h NUMERIC(8,2),
                ADD COLUMN IF NOT EXISTS b365_line NUMERIC(8,2),
                ADD COLUMN IF NOT EXISTS b365_novig_prob_away NUMERIC(6,4),
                ADD COLUMN IF NOT EXISTS delta_b365_prob_2h_cents NUMERIC(6,2),
                ADD COLUMN IF NOT EXISTS fd_line NUMERIC(8,2),
                ADD COLUMN IF NOT EXISTS fd_novig_prob_away NUMERIC(6,4),
                ADD COLUMN IF NOT EXISTS dk_line NUMERIC(8,2),
                ADD COLUMN IF NOT EXISTS dk_novig_prob_away NUMERIC(6,4),
                ADD COLUMN IF NOT EXISTS open_line NUMERIC(8,2),
                ADD COLUMN IF NOT EXISTS open_novig_prob_away NUMERIC(6,4),
                ADD COLUMN IF NOT EXISTS circa_cash_away INTEGER,
                ADD COLUMN IF NOT EXISTS circa_tickets_away INTEGER,
                ADD COLUMN IF NOT EXISTS circa_diff_away INTEGER,
                ADD COLUMN IF NOT EXISTS delta_circa_cash_2h INTEGER,
                ADD COLUMN IF NOT EXISTS diff_ex_minus_pin_prob_cents NUMERIC(6,2),
                ADD COLUMN IF NOT EXISTS diff_ex_minus_b365_prob_cents NUMERIC(6,2),
                ADD COLUMN IF NOT EXISTS diff_pin_minus_dk_prob_cents NUMERIC(6,2),
                ADD COLUMN IF NOT EXISTS diff_pin_minus_open_prob_cents NUMERIC(6,2),
                ADD COLUMN IF NOT EXISTS diff_ex_minus_circa_cash INTEGER,
                ADD COLUMN IF NOT EXISTS ex_and_pin_steam_agree BOOLEAN DEFAULT FALSE,
                ADD COLUMN IF NOT EXISTS ex_and_circa_agree BOOLEAN DEFAULT FALSE;

            CREATE INDEX IF NOT EXISTS idx_res_ex_sum_game_id
                ON research.exchange_pregame_summary(game_id);
            CREATE INDEX IF NOT EXISTS idx_res_ex_sum_date_sport
                ON research.exchange_pregame_summary(game_date, sport);
            """
        )


# ==============================================================================
# 2. Orderbook Microstructure Math
# ==============================================================================

def compute_orderbook_microstructure(
    bids_away: List[Tuple[float, float, int]],
    bids_home: List[Tuple[float, float, int]],
    market_type: str = "moneyline",
    line: Optional[float] = None,
    volume_usd: Optional[float] = None,
    matched_vol_pct_away: Optional[int] = None,
    ask_away_override: Optional[float] = None,
    ask_home_override: Optional[float] = None,
    is_three_way: bool = False,
) -> Optional[Dict[str, Any]]:
    clean_a = [
        (float(p), float(q), max(1, int(cnt)))
        for p, q, cnt in bids_away
        if MIN_VALID_PRICE <= float(p) <= 0.985 and float(q) > 0
    ]
    clean_b = [
        (float(p), float(q), max(1, int(cnt)))
        for p, q, cnt in bids_home
        if MIN_VALID_PRICE <= float(p) <= 0.985 and float(q) > 0
    ]
    if not clean_a or not clean_b:
        return None

    clean_a.sort(key=lambda x: x[0], reverse=True)
    clean_b.sort(key=lambda x: x[0], reverse=True)

    best_bid_a = max(0.01, min(0.99, clean_a[0][0]))
    best_bid_b = max(0.01, min(0.99, clean_b[0][0]))

    min_sum = 0.35 if is_three_way else 0.55
    if (best_bid_a + best_bid_b) < min_sum:
        return None

    best_ask_a = (
        min(0.99, float(ask_away_override))
        if (ask_away_override is not None and ask_away_override >= best_bid_a)
        else max(best_bid_a, min(0.99, 1.0 - best_bid_b))
    )
    best_ask_b = (
        min(0.99, float(ask_home_override))
        if (ask_home_override is not None and ask_home_override >= best_bid_b)
        else max(best_bid_b, min(0.99, 1.0 - best_bid_a))
    )

    spread_a = max(0.0, best_ask_a - best_bid_a)
    spread_cents = round(spread_a * 100.0, 2)
    mid_prob_a = (best_bid_a + best_ask_a) / 2.0
    two_way_mid_a = best_bid_a / (best_bid_a + best_bid_b)

    top_c_a = clean_a[0][1]
    top_c_b = clean_b[0][1]
    top_imbalance = top_c_a / (top_c_a + top_c_b) if (top_c_a + top_c_b) > 0 else 0.5
    microprice_a = best_bid_a + top_imbalance * spread_a
    microprice_edge_cents = round((microprice_a - mid_prob_a) * 100.0, 3)

    near_usd_a = near_c_a = 0.0
    orders_a = 0
    for p, q, cnt in clean_a:
        dist = max(0.0, best_bid_a - p)
        if dist <= NEAR_TOUCH_BAND:
            w = math.exp(-DECAY_LAMBDA * dist)
            near_c_a += q * w
            near_usd_a += (p * q) * w
            orders_a += cnt

    near_usd_b = near_c_b = 0.0
    orders_b = 0
    for p, q, cnt in clean_b:
        dist = max(0.0, best_bid_b - p)
        if dist <= NEAR_TOUCH_BAND:
            w = math.exp(-DECAY_LAMBDA * dist)
            near_c_b += q * w
            near_usd_b += (p * q) * w
            orders_b += cnt

    tot_c = near_c_a + near_c_b
    tot_usd = near_usd_a + near_usd_b
    tot_ord = orders_a + orders_b
    if tot_c <= 0 or tot_usd <= 0:
        return None

    cash_pct_away = int(round(100.0 * near_c_a / tot_c))
    raw_usd_pct_away = int(round(100.0 * near_usd_a / tot_usd))
    orders_pct_away = int(round(100.0 * orders_a / tot_ord)) if tot_ord > 0 else 50
    cash_minus_orders_away = cash_pct_away - orders_pct_away
    depth_vs_prob_diff_away = round(raw_usd_pct_away - (two_way_mid_a * 100.0), 2)

    net_cash_skew = (cash_pct_away - 50.0) * 2.0
    net_top_skew = (top_imbalance * 100.0 - 50.0) * 2.0
    sig_strength = round(0.60 * net_cash_skew + 0.25 * float(cash_minus_orders_away) + 0.15 * net_top_skew, 2)

    if abs(sig_strength) < 5.0 and abs(cash_pct_away - 50) < 3:
        bigger_side = "NEUTRAL"
    elif market_type == "total":
        bigger_side = "OVER" if sig_strength >= 0 else "UNDER"
    else:
        bigger_side = "AWAY" if sig_strength >= 0 else "HOME"

    vol_val = round(float(volume_usd), 2) if volume_usd is not None else 0.0
    cash_total_usd = round(max(vol_val, tot_usd), 2)

    return {
        "line": line,
        "bid_away": round(best_bid_a, 4),
        "ask_away": round(best_ask_a, 4),
        "mid_prob_away": round(two_way_mid_a, 4),
        "microprice_away": round(microprice_a, 4),
        "bid_ask_spread_cents": spread_cents,
        "microprice_edge_cents": microprice_edge_cents,
        "near_bid_usd_away": round(near_usd_a, 2),
        "near_bid_usd_home": round(near_usd_b, 2),
        "total_book_usd": round(tot_usd, 2),
        "volume_usd": vol_val,
        "cash_total_usd": cash_total_usd,
        "matched_vol_pct_away": matched_vol_pct_away,
        "cash_pct_away": cash_pct_away,
        "raw_usd_pct_away": raw_usd_pct_away,
        "orders_pct_away": orders_pct_away,
        "cash_minus_orders_away": cash_minus_orders_away,
        "depth_vs_prob_diff_away": depth_vs_prob_diff_away,
        "bigger_cash_side": bigger_side,
        "cash_signal_strength": sig_strength,
    }


# ==============================================================================
# 3. In-Memory Window Matcher (`T-window -> T-0` pre-filtered board games)
# ==============================================================================

class WindowGameIndex:
    """
    Loads ONLY pre-game matches starting within `[now_et, now_et + window_minutes]`
    from `sports.data` (and `sports.tennis`) once per run — including live Circa/DK/Pikkit
    fields from `sports.data` — and performs zero-SQL in-memory team/player matching.
    """

    def __init__(
        self,
        cur,
        resolver: CoversTeamResolver,
        window_minutes: int = 125,
        target_sports: Optional[Set[str]] = None,
    ):
        self.resolver = resolver
        self.window_minutes = window_minutes
        self.now_et = dt.datetime.now(NY_TZ).replace(tzinfo=None)
        self.games: List[Dict[str, Any]] = []
        self.by_sport: Dict[str, List[Dict[str, Any]]] = {}
        self.by_key: Dict[Tuple[str, int], Dict[str, Any]] = {}
        self.active_sports: Set[str] = set()
        self._load(cur, target_sports)

    def _load(self, cur, target_sports: Optional[Set[str]]) -> None:
        end_et = self.now_et + dt.timedelta(minutes=self.window_minutes)
        for tbl in ("data", "tennis"):
            try:
                cur.execute(
                    f"""
                    SELECT id, UPPER(sport), date, away_team, home_team, status, is_final,
                           cash_circa, tickets_circa, cash_circa_ml, tickets_circa_ml,
                           cash_circa_t, tickets_circa_t,
                           line_spread_dk, line_total_dk, line_moneyline_dk,
                           close, close_ml, close_t
                    FROM sports.{tbl}
                    WHERE date > %s
                      AND date <= %s
                      AND date::time != '00:00:00'
                      AND (is_final IS NOT TRUE)
                    ORDER BY date ASC, id ASC
                    """,
                    (self.now_et, end_et),
                )
                for r in cur.fetchall():
                    (
                        gid, sp, gdt, away, home, status, is_final,
                        c_ci, t_ci, c_ci_ml, t_ci_ml, c_ci_t, t_ci_t,
                        sp_dk, tot_dk, ml_dk, cl_sp, cl_ml, cl_t,
                    ) = r
                    sp_norm = "CFB" if sp in ("CFB", "NCAAF") else ("CBB" if sp in ("CBB", "NCAAB") else ("TEN" if sp == "TENNIS" else sp))
                    if target_sports and sp_norm not in target_sports:
                        continue
                    if is_kicked_off_py(gdt, status=status, is_final=is_final, now_et=self.now_et, grace_minutes=0):
                        continue
                    mins_to_ko = max(0, int(round((gdt - self.now_et).total_seconds() / 60.0)))
                    a_aliases = self.resolver.expand_aliases(sp_norm, away)
                    h_aliases = self.resolver.expand_aliases(sp_norm, home)
                    a_norms = {norm_alnum_team(x) for x in a_aliases if x}
                    h_norms = {norm_alnum_team(x) for x in h_aliases if x}
                    a_last = norm_alnum_team(away.split()[-1]) if away and away.split() else ""
                    h_last = norm_alnum_team(home.split()[-1]) if home and home.split() else ""

                    entry = {
                        "id": gid,
                        "board_table": tbl,
                        "board_game_id": gid,
                        "game_id": gid if tbl == "data" else None,
                        "tennis_game_id": gid if tbl == "tennis" else None,
                        "sport": sp_norm,
                        "date": gdt,
                        "away_team": (away or "").strip(),
                        "home_team": (home or "").strip(),
                        "mins_to_kickoff": mins_to_ko,
                        "away_norms": a_norms,
                        "home_norms": h_norms,
                        "away_last": a_last,
                        "home_last": h_last,
                        "circa_splits": {
                            "spread": (c_ci, t_ci, cl_sp if cl_sp is not None else sp_dk),
                            "moneyline": (c_ci_ml, t_ci_ml, cl_ml if cl_ml is not None else ml_dk),
                            "total": (c_ci_t, t_ci_t, cl_t if cl_t is not None else tot_dk),
                        },
                    }
                    self.games.append(entry)
                    self.by_sport.setdefault(sp_norm, []).append(entry)
                    self.by_key[(tbl, int(gid))] = entry
                    self.active_sports.add(sp_norm)
            except Exception:
                continue

    def match(
        self,
        sport: str,
        raw_away: str,
        raw_home: str,
        event_date: Optional[dt.date] = None,
    ) -> Tuple[Optional[Dict[str, Any]], bool]:
        sp = sport.upper()
        cands = self.by_sport.get(sp)
        if not cands:
            return None, False

        res_a = self.resolver.resolve(sp, raw_away)
        res_h = self.resolver.resolve(sp, raw_home)
        in_a = {norm_alnum_team(x) for x in self.resolver.expand_aliases(sp, res_a, raw_away) if x}
        in_h = {norm_alnum_team(x) for x in self.resolver.expand_aliases(sp, res_h, raw_home) if x}
        in_a_last = norm_alnum_team(raw_away.split()[-1]) if raw_away and raw_away.split() else ""
        in_h_last = norm_alnum_team(raw_home.split()[-1]) if raw_home and raw_home.split() else ""

        def _side_hit(in_norms: Set[str], in_last: str, db_norms: Set[str], db_last: str) -> bool:
            if in_norms & db_norms:
                return True
            for a in in_norms:
                if len(a) >= 4:
                    for b in db_norms:
                        if len(b) >= 4 and (a in b or b in a):
                            return True
            if sp == "TEN" and in_last and db_last and len(in_last) >= 4 and in_last == db_last:
                return True
            return False

        for g in cands:
            if event_date is not None and abs((g["date"].date() - event_date).days) > 1:
                continue
            if _side_hit(in_a, in_a_last, g["away_norms"], g["away_last"]) and _side_hit(in_h, in_h_last, g["home_norms"], g["home_last"]):
                return g, False
            if _side_hit(in_a, in_a_last, g["home_norms"], g["home_last"]) and _side_hit(in_h, in_h_last, g["away_norms"], g["away_last"]):
                return g, True
        return None, False


def _match_outcome_to_side(outcome_name: str, raw_away: str, raw_home: str) -> Optional[str]:
    on = re.sub(r"[+-]?\d+(?:\.\d+)?$", "", (outcome_name or "").strip()).strip()
    on_norm = norm_alnum_team(on)
    a_norm = norm_alnum_team(raw_away)
    h_norm = norm_alnum_team(raw_home)
    if not on_norm:
        return None
    if on_norm == a_norm or on_norm in a_norm or a_norm in on_norm:
        return "away"
    if on_norm == h_norm or on_norm in h_norm or h_norm in on_norm:
        return "home"
    a_last = norm_alnum_team(raw_away.split()[-1]) if raw_away.split() else ""
    h_last = norm_alnum_team(raw_home.split()[-1]) if raw_home.split() else ""
    on_last = norm_alnum_team(on.split()[-1]) if on.split() else ""
    if on_last and a_last and on_last == a_last:
        return "away"
    if on_last and h_last and on_last == h_last:
        return "home"
    if len(on_norm) in (2, 3):
        a_w = [norm_alnum_team(w) for w in raw_away.split() if w]
        h_w = [norm_alnum_team(w) for w in raw_home.split() if w]
        if a_norm.startswith(on_norm) or (len(a_w) >= 2 and (a_w[0][:1] + a_w[1][: len(on_norm) - 1]) == on_norm):
            return "away"
        if h_norm.startswith(on_norm) or (len(h_w) >= 2 and (h_w[0][:1] + h_w[1][: len(on_norm) - 1]) == on_norm):
            return "home"
        if len(a_w) >= 3 and (a_w[0][:1] + a_w[1][:1] + a_w[2][:1]) == on_norm:
            return "away"
        if len(h_w) >= 3 and (h_w[0][:1] + h_w[1][:1] + h_w[2][:1]) == on_norm:
            return "home"
    return None


def _split_matchup_title(title: str) -> Optional[Tuple[str, str]]:
    if not title:
        return None
    cleaned = re.sub(
        r"\s*(?::\s*(?:Spread|Total.*|Point Total.*)|-\s*(?:More Markets|Exact Score|Player Props|Total Corners|Halftime).*|"
        r"\s+(?:Quarterfinals?|Semifinals?|Finals?|Round of \d+|Qualifying|Group Stage|1st Round|2nd Round|3rd Round))$",
        "",
        title.strip(),
        flags=re.IGNORECASE,
    )
    if ": " in cleaned and (" vs" in cleaned.lower() or " @" in cleaned.lower() or " at " in cleaned.lower()):
        cleaned = cleaned.split(": ", 1)[1].strip()
    for sep in (" @ ", " at ", " vs. ", " vs ", " v "):
        if sep in cleaned:
            parts = cleaned.split(sep, 1)
            return parts[0].strip(), parts[1].strip()
    return None


# ==============================================================================
# 4. Exchange Adapters (Kalshi, Polymarket, Matchbook, Smarkets, Novig)
# ==============================================================================

KALSHI_BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_SERIES_SPECS: List[Tuple[str, str, str, str]] = [
    ("KXNFLGAME", "NFL", "NFL", "moneyline"), ("KXNFLSPREAD", "NFL", "NFL", "spread"), ("KXNFLTOTAL", "NFL", "NFL", "total"),
    ("KXNCAAFGAME", "CFB", "NCAAF", "moneyline"), ("KXNCAAFSPREAD", "CFB", "NCAAF", "spread"), ("KXNCAAFTOTAL", "CFB", "NCAAF", "total"),
    ("KXNBAGAME", "NBA", "NBA", "moneyline"), ("KXNBASPREAD", "NBA", "NBA", "spread"), ("KXNBATOTAL", "NBA", "NBA", "total"),
    ("KXNCAAMBGAME", "CBB", "NCAAB", "moneyline"), ("KXNCAAMBSPREAD", "CBB", "NCAAB", "spread"), ("KXNCAAMBTOTAL", "CBB", "NCAAB", "total"),
    ("KXNHLGAME", "NHL", "NHL", "moneyline"), ("KXNHLSPREAD", "NHL", "NHL", "spread"), ("KXNHLTOTAL", "NHL", "NHL", "total"),
    ("KXMLBGAME", "MLB", "MLB", "moneyline"), ("KXWNBAGAME", "WNBA", "WNBA", "moneyline"),
    ("KXATPMATCH", "TEN", "ATP", "moneyline"), ("KXATPCHALLENGERMATCH", "TEN", "ATP Challenger", "moneyline"),
    ("KXWTAMATCH", "TEN", "WTA", "moneyline"), ("KXWTACHALLENGERMATCH", "TEN", "WTA Challenger", "moneyline"),
    ("KXEPLGAME", "SOC", "EPL", "moneyline"), ("KXEPLSPREAD", "SOC", "EPL", "spread"), ("KXEPLTOTAL", "SOC", "EPL", "total"),
    ("KXUCLGAME", "SOC", "UCL", "moneyline"), ("KXLALIGAGAME", "SOC", "LaLiga", "moneyline"),
    ("KXSERIEAGAME", "SOC", "Serie A", "moneyline"), ("KXBUNDESLIGAGAME", "SOC", "Bundesliga", "moneyline"),
    ("KXLIGUE1GAME", "SOC", "Ligue 1", "moneyline"), ("KXMLSGAME", "SOC", "MLS", "moneyline"),
    ("KXLIGAMXGAME", "SOC", "Liga MX", "moneyline"), ("KXUFCFIGHT", "UFC", "UFC", "moneyline"),
]
MONTH_MAP = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6, "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}


def _parse_kalshi_date(ticker: str) -> Optional[dt.date]:
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})", ticker or "")
    if not m: return None
    mo = MONTH_MAP.get(m.group(2).upper())
    if not mo: return None
    try: return dt.date(2000 + int(m.group(1)), mo, int(m.group(3)))
    except ValueError: return None


def _kalshi_rungs(levels: List[Any]) -> List[Tuple[float, float, int]]:
    out = []
    for lv in levels or []:
        if isinstance(lv, (list, tuple)) and len(lv) >= 2:
            try:
                p, q = float(lv[0]), float(lv[1])
                if p > 0 and q > 0: out.append((p, q, 1))
            except Exception: continue
    return out


def fetch_kalshi_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    tasks: Dict[Tuple[str, int, str], Dict[str, Any]] = {}
    for st, sport, league, mtype in KALSHI_SERIES_SPECS:
        if sport not in idx.active_sports:
            continue
        js = _get_json(f"{KALSHI_BASE_URL}/events", params={"series_ticker": st, "status": "open", "with_nested_markets": "true", "limit": 100}, timeout=8)
        if not js: continue
        for ev in js.get("events") or []:
            teams = _split_matchup_title(ev.get("title") or "")
            if not teams: continue
            g, is_inv = idx.match(sport, teams[0], teams[1], event_date=_parse_kalshi_date(ev.get("event_ticker") or ""))
            if not g or not (ev.get("markets") or []): continue
            tasks[(g["board_table"], g["board_game_id"], mtype)] = {
                "sport": sport, "league": league, "market_type": mtype,
                "raw_away": teams[0], "raw_home": teams[1], "db_game": g, "is_inv": is_inv, "markets": ev["markets"],
            }
    if not tasks:
        return []

    def _run_task(t: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        mtype, mkts, raw_a, raw_h, g, is_inv = t["market_type"], t["markets"], t["raw_away"], t["raw_home"], t["db_game"], t["is_inv"]
        def _mid_dist(m):
            try:
                yb, ya = float(m.get("yes_bid_dollars") or 0), float(m.get("yes_ask_dollars") or 1)
                return 999.0 if (yb <= 0.02 and ya >= 0.98) else abs((yb + ya) / 2.0 - 0.50)
            except Exception: return 999.0

        if mtype == "moneyline":
            away_m = home_m = None
            for m in mkts:
                sub = (m.get("yes_sub_title") or m.get("title") or "").strip()
                if sub.lower() in ("tie", "draw", "tie is the result"): continue
                side = _match_outcome_to_side(sub, raw_a, raw_h)
                if not side: continue
                bs = ("home" if side == "away" else "away") if is_inv else side
                if bs == "away": away_m = m
                else: home_m = m
            if not away_m or not home_m: return None
            ob_a = (_get_json(f"{KALSHI_BASE_URL}/markets/{away_m['ticker']}/orderbook") or {}).get("orderbook_fp") or {}
            ob_h = (_get_json(f"{KALSHI_BASE_URL}/markets/{home_m['ticker']}/orderbook") or {}).get("orderbook_fp") or {}
            ba, bh = _kalshi_rungs(ob_a.get("yes_dollars") or []), _kalshi_rungs(ob_h.get("yes_dollars") or [])
            na, nh = _kalshi_rungs(ob_a.get("no_dollars") or []), _kalshi_rungs(ob_h.get("no_dollars") or [])
            is_soc = t["sport"] == "SOC"
            ask_a = ask_h = None
            if is_soc:
                vna = [p for p, _, _ in na if MIN_VALID_PRICE <= p <= 0.985]
                vnh = [p for p, _, _ in nh if MIN_VALID_PRICE <= p <= 0.985]
                if vna: ask_a = round(1.0 - max(vna), 4)
                if vnh: ask_h = round(1.0 - max(vnh), 4)
            else:
                for src, dst_name in ((ba + nh, "a"), (bh + na, "h")):
                    agg: Dict[float, List[float]] = {}
                    for p, q, c in src:
                        agg.setdefault(p, [0.0, 0])
                        agg[p][0] += q; agg[p][1] += c
                    if dst_name == "a": ba = [(p, v[0], int(v[1])) for p, v in agg.items()]
                    else: bh = [(p, v[0], int(v[1])) for p, v in agg.items()]
            vol = float(away_m.get("volume_fp") or 0) + float(home_m.get("volume_fp") or 0)
            metrics = compute_orderbook_microstructure(ba, bh, market_type="moneyline", volume_usd=vol, ask_away_override=ask_a, ask_home_override=ask_h, is_three_way=is_soc)
            return {"db_game": g, "sport": t["sport"], "league": t["league"], "exchange": "kalshi", "market_type": "moneyline", "metrics": metrics} if metrics else None

        best_m = min(mkts, key=_mid_dist)
        if _mid_dist(best_m) > 500: return None
        ob = (_get_json(f"{KALSHI_BASE_URL}/markets/{best_m['ticker']}/orderbook") or {}).get("orderbook_fp") or {}
        yr, nr = _kalshi_rungs(ob.get("yes_dollars") or []), _kalshi_rungs(ob.get("no_dollars") or [])
        vol, strike = float(best_m.get("volume_fp") or 0), best_m.get("floor_strike")
        if mtype == "total":
            metrics = compute_orderbook_microstructure(yr, nr, market_type="total", line=(float(strike) if strike is not None else None), volume_usd=vol)
        else:
            sub = (best_m.get("yes_sub_title") or best_m.get("title") or "").strip()
            tp = re.sub(r"\s+wins by over.*$", "", sub, flags=re.IGNORECASE).strip()
            side = _match_outcome_to_side(tp, raw_a, raw_h) or "home"
            by = ("home" if side == "away" else "away") if is_inv else side
            lv = (-float(strike) if by == "home" else float(strike)) if strike is not None else None
            metrics = compute_orderbook_microstructure(yr if by == "away" else nr, nr if by == "away" else yr, market_type="spread", line=lv, volume_usd=vol)
        return {"db_game": g, "sport": t["sport"], "league": t["league"], "exchange": "kalshi", "market_type": mtype, "metrics": metrics} if metrics else None

    out = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for res in pool.map(_run_task, tasks.values()):
            if res: out.append(res)
    return out


POLY_GAMMA_URL = "https://gamma-api.polymarket.com"
POLY_CLOB_URL = "https://clob.polymarket.com"
POLY_SERIES_SPECS: List[Tuple[int, str, str]] = [
    (12185, "NFL", "NFL"), (12756, "CFB", "NCAAF"),
    (10345, "NBA", "NBA"), (10470, "CBB", "NCAAB"), (10105, "WNBA", "WNBA"),
    (10346, "NHL", "NHL"),
    (10365, "TEN", "ATP"), (10366, "TEN", "WTA"), (12826, "TEN", "Davis Cup"),
    (10188, "SOC", "EPL"), (10204, "SOC", "UCL"), (10193, "SOC", "LaLiga"),
    (10292, "SOC", "Super Lig"), (10286, "SOC", "Eredivisie"),
    (10355, "SOC", "EFL Championship"), (10189, "SOC", "MLS"), (38, "UFC", "UFC"),
]


def fetch_polymarket_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    min_iso = (dt.datetime.now(UTC_TZ) - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    buckets: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for sid, sport, league in POLY_SERIES_SPECS:
        if sport not in idx.active_sports: continue
        events = _get_json(f"{POLY_GAMMA_URL}/events", params={"active": "true", "closed": "false", "series_id": sid, "end_date_min": min_iso, "limit": 100}, timeout=8)
        if not isinstance(events, list): continue
        for ev in events:
            title = ev.get("title") or ""
            if any(k in title.lower() for k in ("exact score", "player props", "total corners")): continue
            teams = _split_matchup_title(title)
            if not teams: continue
            raw_dt = ev.get("startTime") or ev.get("endDate") or ev.get("startDate")
            ev_date = None
            if raw_dt:
                try: ev_date = dt.datetime.fromisoformat(str(raw_dt).replace("Z", "+00:00")).astimezone(NY_TZ).date()
                except Exception: pass
            g, is_inv = idx.match(sport, teams[0], teams[1], event_date=ev_date)
            if not g: continue
            bk = buckets.setdefault((g["board_table"], g["board_game_id"]), {"sport": sport, "league": league, "raw_away": teams[0], "raw_home": teams[1], "db_game": g, "is_inv": is_inv, "markets": []})
            bk["markets"].extend(ev.get("markets") or [])
    if not buckets: return []

    def _clob(tid: str):
        js = _get_json(f"{POLY_CLOB_URL}/book", params={"token_id": tid})
        if not isinstance(js, dict): return [], []
        b0 = [(float(b["price"]), float(b["size"]), 1) for b in (js.get("bids") or []) if float(b.get("price") or 0) > 0 and float(b.get("size") or 0) > 0]
        b1 = [(round(1.0 - float(a["price"]), 4), float(a["size"]), 1) for a in (js.get("asks") or []) if 0 < float(a.get("price") or 0) < 1 and float(a.get("size") or 0) > 0]
        return b0, b1

    def _jlist(v) -> List[str]:
        if isinstance(v, list): return [str(x) for x in v]
        if isinstance(v, str) and v.strip():
            try: return [str(x) for x in json.loads(v)]
            except Exception: return []
        return []

    def _proc(bk: Dict[str, Any]) -> List[Dict[str, Any]]:
        mkts, raw_a, raw_h, g, is_inv = bk["markets"], bk["raw_away"], bk["raw_home"], bk["db_game"], bk["is_inv"]
        res = []
        def _mc(m):
            try:
                bb, ba = float(m.get("bestBid") or 0), float(m.get("bestAsk") or 1)
                return 999.0 if (bb <= 0.01 and ba >= 0.99) else abs((bb + ba) / 2.0 - 0.50)
            except Exception: return 999.0

        ml = [m for m in mkts if (m.get("sportsMarketType") == "moneyline" or (m.get("sportsMarketType") is None and m.get("groupItemTitle") is None)) and m.get("bestBid") is not None]
        sp = [m for m in mkts if m.get("sportsMarketType") == "spreads" and m.get("bestBid") is not None]
        tot = [m for m in mkts if m.get("sportsMarketType") == "totals" and m.get("bestBid") is not None]

        if ml:
            o0 = _jlist(ml[0].get("outcomes"))
            if len(ml) >= 2 and {x.lower() for x in o0} == {"yes", "no"}:
                am = hm = None
                for m in ml:
                    q = m.get("question") or ""
                    if "draw" in q.lower() or "tie" in q.lower(): continue
                    sd = _match_outcome_to_side(q, raw_a, raw_h)
                    if not sd: continue
                    bs = ("home" if sd == "away" else "away") if is_inv else sd
                    if bs == "away": am = m
                    else: hm = m
                if am and hm:
                    ta, th = _jlist(am.get("clobTokenIds")), _jlist(hm.get("clobTokenIds"))
                    if ta and th:
                        ba, na = _clob(ta[0]); bh, nh = _clob(th[0])
                        vna = [p for p, _, _ in na if MIN_VALID_PRICE <= p <= 0.985]
                        vnh = [p for p, _, _ in nh if MIN_VALID_PRICE <= p <= 0.985]
                        met = compute_orderbook_microstructure(ba, bh, market_type="moneyline", volume_usd=float(am.get("volume") or 0) + float(hm.get("volume") or 0), ask_away_override=(round(1.0 - max(vna), 4) if vna else None), ask_home_override=(round(1.0 - max(vnh), 4) if vnh else None), is_three_way=True)
                        if met: res.append({"db_game": g, "sport": bk["sport"], "league": bk["league"], "exchange": "polymarket", "market_type": "moneyline", "metrics": met})
            else:
                m0 = ml[0]
                outs, tids = _jlist(m0.get("outcomes")), _jlist(m0.get("clobTokenIds"))
                if len(outs) == 2 and len(tids) >= 2:
                    b0, b1 = _clob(tids[0])
                    s0 = _match_outcome_to_side(outs[0], raw_a, raw_h) or "away"
                    bs0 = ("home" if s0 == "away" else "away") if is_inv else s0
                    met = compute_orderbook_microstructure(b0 if bs0 == "away" else b1, b1 if bs0 == "away" else b0, market_type="moneyline", volume_usd=float(m0.get("volume") or 0))
                    if met: res.append({"db_game": g, "sport": bk["sport"], "league": bk["league"], "exchange": "polymarket", "market_type": "moneyline", "metrics": met})

        if sp:
            m = min(sp, key=_mc)
            if _mc(m) < 500:
                outs, tids = _jlist(m.get("outcomes")), _jlist(m.get("clobTokenIds"))
                if len(outs) == 2 and len(tids) >= 2:
                    b0, b1 = _clob(tids[0])
                    s0 = _match_outcome_to_side(outs[0], raw_a, raw_h) or "away"
                    bs0 = ("home" if s0 == "away" else "away") if is_inv else s0
                    rl = m.get("line")
                    lv = (float(rl) if bs0 == "home" else -float(rl)) if rl is not None else None
                    met = compute_orderbook_microstructure(b0 if bs0 == "away" else b1, b1 if bs0 == "away" else b0, market_type="spread", line=lv, volume_usd=float(m.get("volume") or 0))
                    if met: res.append({"db_game": g, "sport": bk["sport"], "league": bk["league"], "exchange": "polymarket", "market_type": "spread", "metrics": met})

        if tot:
            m = min(tot, key=_mc)
            if _mc(m) < 500:
                outs, tids = _jlist(m.get("outcomes")), _jlist(m.get("clobTokenIds"))
                if len(outs) == 2 and len(tids) >= 2:
                    b0, b1 = _clob(tids[0])
                    is_o = outs[0].strip().lower().startswith("over")
                    lv = float(m["line"]) if m.get("line") is not None else None
                    met = compute_orderbook_microstructure(b0 if is_o else b1, b1 if is_o else b0, market_type="total", line=lv, volume_usd=float(m.get("volume") or 0))
                    if met: res.append({"db_game": g, "sport": bk["sport"], "league": bk["league"], "exchange": "polymarket", "market_type": "total", "metrics": met})
        return res

    out = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for chunk in pool.map(_proc, buckets.values()): out.extend(chunk)
    return out


MATCHBOOK_EVENTS_URL = "https://api.matchbook.com/edge/rest/events"
MATCHBOOK_SPORT_IDS = {"NFL": 1, "CFB": 2, "MLB": 3, "NBA": 4, "CBB": 5, "NHL": 6, "TEN": 9, "SOC": 15, "UFC": 126}


def fetch_matchbook_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    sids = [str(MATCHBOOK_SPORT_IDS[sp]) for sp in idx.active_sports if sp in MATCHBOOK_SPORT_IDS]
    if not sids: return []
    sid_to_sport = {v: k for k, v in MATCHBOOK_SPORT_IDS.items()}
    now_ts = int(dt.datetime.now(UTC_TZ).timestamp())
    end_ts = now_ts + (idx.window_minutes + 15) * 60

    events_all: List[Dict[str, Any]] = []
    for offset in range(0, 400, 100):
        js = _get_json(
            MATCHBOOK_EVENTS_URL,
            params={"after": now_ts - 900, "before": end_ts, "sport-ids": ",".join(sids), "states": "open", "exchange-type": "back-lay", "odds-type": "DECIMAL", "include-prices": "true", "price-depth": 5, "per-page": 100, "offset": offset},
            timeout=8,
        )
        if not isinstance(js, dict): break
        batch = js.get("events") or []
        events_all.extend(batch)
        if len(batch) < 100 or (offset + len(batch)) >= int(js.get("total") or 0): break

    out = []
    for ev in events_all:
        sport = sid_to_sport.get(ev.get("sport-id"))
        if not sport: continue
        teams = _split_matchup_title(ev.get("name") or "")
        if not teams: continue
        ev_date = None
        if ev.get("start"):
            try: ev_date = dt.datetime.fromisoformat(str(ev["start"]).replace("Z", "+00:00")).astimezone(NY_TZ).date()
            except Exception: pass
        g, is_inv = idx.match(sport, teams[0], teams[1], event_date=ev_date)
        if not g: continue

        def _mb_rungs(rn):
            bids, asks = [], []
            for pr in rn.get("prices") or []:
                od, amt = float(pr.get("decimal-odds") or pr.get("odds") or 0), float(pr.get("available-amount") or 0)
                if od <= 1.01 or amt <= 0: continue
                p = round(1.0 / od, 4)
                if pr.get("side") == "lay": bids.append((p, amt * od, 1))
                elif pr.get("side") == "back": asks.append(p)
            return bids, (min(asks) if asks else None)

        best_by_type: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        for mkt in ev.get("markets") or []:
            mt_raw = (mkt.get("market-type") or "").lower()
            if mt_raw in ("money_line", "one_x_two"): mtype = "moneyline"
            elif mt_raw == "handicap": mtype = "spread"
            elif mt_raw == "total": mtype = "total"
            else: continue
            ra = rh = None; lv = None
            for rn in mkt.get("runners") or []:
                rnm = (rn.get("name") or "").strip()
                if mtype == "total":
                    if rnm.lower().startswith("over"):
                        ra = rn
                        mn = re.search(r"(\d+(?:\.\d+)?)", rnm)
                        if mn: lv = float(mn.group(1))
                    elif rnm.lower().startswith("under"): rh = rn
                else:
                    if rnm.lower() in ("draw", "tie"): continue
                    sd = _match_outcome_to_side(rnm, teams[0], teams[1])
                    if not sd: continue
                    bs = ("home" if sd == "away" else "away") if is_inv else sd
                    if bs == "away": ra = rn
                    else:
                        rh = rn
                        if mtype == "spread":
                            ms = re.search(r"([+-]?\d+(?:\.\d+)?)\s*$", rnm)
                            if ms: lv = float(ms.group(1))
            if not ra or not rh: continue
            ba, ask_a = _mb_rungs(ra); bh, ask_h = _mb_rungs(rh)
            va, vh = float(ra.get("volume") or 0), float(rh.get("volume") or 0)
            tv = va + vh
            mpct = int(round(100.0 * va / tv)) if tv >= 100.0 else None
            met = compute_orderbook_microstructure(ba, bh, market_type=mtype, line=lv, volume_usd=max(float(mkt.get("volume") or 0), tv), matched_vol_pct_away=mpct, ask_away_override=ask_a, ask_home_override=ask_h, is_three_way=(mt_raw == "one_x_two"))
            if met:
                # For moneyline prefer highest liquidity; for spread/total prefer main line (closest to 50/50)
                score = -float(met["cash_total_usd"]) if mtype == "moneyline" else abs(float(met["mid_prob_away"]) - 0.50)
                rec = {"db_game": g, "sport": sport, "league": sport, "exchange": "matchbook", "market_type": mtype, "metrics": met}
                if mtype not in best_by_type or score < best_by_type[mtype][0]:
                    best_by_type[mtype] = (score, rec)
        for _, rec in best_by_type.values():
            out.append(rec)
    return out


SMARKETS_BASE_URL = "https://api.smarkets.com/v3"
SMARKETS_DOMAIN_MAP = {
    "NFL": "american_football", "CFB": "american_football",
    "NBA": "basketball", "CBB": "basketball", "WNBA": "basketball",
    "NHL": "ice_hockey", "TEN": "tennis", "SOC": "football", "MLB": "baseball", "UFC": "mma",
}


def fetch_smarkets_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    domains = sorted({SMARKETS_DOMAIN_MAP[sp] for sp in idx.active_sports if sp in SMARKETS_DOMAIN_MAP})
    if not domains: return []
    now_utc = dt.datetime.now(UTC_TZ)
    t_min = (now_utc - dt.timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    t_max = (now_utc + dt.timedelta(minutes=idx.window_minutes + 15)).strftime("%Y-%m-%dT%H:%M:%SZ")

    matched = []
    for dom in domains:
        js = _get_json(f"{SMARKETS_BASE_URL}/events/", params={"state": "upcoming", "type_domain": dom, "type_scope": "single_event", "start_datetime_min": t_min, "start_datetime_max": t_max, "limit": 100}, timeout=8)
        if not isinstance(js, dict): continue
        for ev in js.get("events") or []:
            teams = _split_matchup_title(ev.get("name") or "")
            if not teams: continue
            ev_date = None
            if ev.get("start_datetime"):
                try: ev_date = dt.datetime.fromisoformat(str(ev["start_datetime"]).replace("Z", "+00:00")).astimezone(NY_TZ).date()
                except Exception: pass
            for sp in [s for s, d in SMARKETS_DOMAIN_MAP.items() if d == dom and s in idx.active_sports]:
                g, is_inv = idx.match(sp, teams[0], teams[1], event_date=ev_date)
                if g:
                    matched.append((ev["id"], sp, teams[0], teams[1], g, is_inv))
                    break
    if not matched: return []

    def _proc_sm(item):
        eid, sp, raw_a, raw_h, g, is_inv = item
        mkts = (_get_json(f"{SMARKETS_BASE_URL}/events/{eid}/markets/") or {}).get("markets") or []
        chosen = next((m for m in mkts if (m.get("market_type") or {}).get("name") in ("WINNER_2_WAY", "WINNER_3_WAY")), None)
        if not chosen: return []
        mid = chosen["id"]
        cts = (_get_json(f"{SMARKETS_BASE_URL}/markets/{mid}/contracts/") or {}).get("contracts") or []
        qs = _get_json(f"{SMARKETS_BASE_URL}/markets/{mid}/quotes/") or {}
        vols = (_get_json(f"{SMARKETS_BASE_URL}/markets/{mid}/volumes/") or {}).get("volumes") or []
        vol_usd = float(vols[0].get("volume") or 0) * GBP_TO_USD_APPROX if vols else 0.0
        cid_a = cid_h = None
        for c in cts:
            nm = (c.get("name") or "").strip()
            if nm.lower() in ("draw", "tie"): continue
            sd = _match_outcome_to_side(nm, raw_a, raw_h)
            if not sd: continue
            bs = ("home" if sd == "away" else "away") if is_inv else sd
            if bs == "away": cid_a = str(c["id"])
            else: cid_h = str(c["id"])
        if not cid_a or not cid_h: return []
        def _sm_r(cid):
            q = qs.get(cid) or {}
            bids = [(round(float(b["price"]) / 10000.0, 4), float(b["quantity"]) * GBP_TO_USD_APPROX / 10000.0, 1) for b in (q.get("bids") or []) if float(b.get("price") or 0) > 0 and float(b.get("quantity") or 0) > 0]
            offs = [round(float(o["price"]) / 10000.0, 4) for o in (q.get("offers") or []) if float(o.get("price") or 0) > 0]
            return bids, (min(offs) if offs else None)
        ba, ask_a = _sm_r(cid_a); bh, ask_h = _sm_r(cid_h)
        met = compute_orderbook_microstructure(ba, bh, market_type="moneyline", volume_usd=vol_usd, ask_away_override=ask_a, ask_home_override=ask_h, is_three_way=((chosen.get("market_type") or {}).get("name") == "WINNER_3_WAY"))
        return [{"db_game": g, "sport": sp, "league": sp, "exchange": "smarkets", "market_type": "moneyline", "metrics": met}] if met else []

    out = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for chunk in pool.map(_proc_sm, matched): out.extend(chunk)
    return out


NOVIG_BASE_URL = "https://api.novig.com/v3/public/catalog"
NOVIG_LEAGUE_MAP: Dict[str, str] = {
    "NFL": "NFL", "NCAAF": "CFB", "NBA": "NBA", "NCAAB": "CBB", "WNBA": "WNBA",
    "NHL": "NHL", "MLB": "MLB", "ATP": "TEN", "WTA": "TEN",
    "EPL": "SOC", "Champions League": "SOC", "Europa League": "SOC",
    "La Liga": "SOC", "Serie A": "SOC", "Bundesliga": "SOC",
    "Ligue 1": "SOC", "MLS": "SOC", "Liga MX": "SOC", "UFC": "UFC",
}


def fetch_novig_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    now_utc = dt.datetime.now(UTC_TZ)
    min_ts_ms = int((now_utc - dt.timedelta(minutes=15)).timestamp() * 1000)
    max_ts_ms = int((now_utc + dt.timedelta(minutes=idx.window_minutes + 15)).timestamp() * 1000)
    matched: Dict[str, Dict[str, Any]] = {}
    after_c = None
    for _ in range(3):
        params: Dict[str, Any] = {"limit": 500}
        if after_c: params["after"] = after_c
        js = _get_json(f"{NOVIG_BASE_URL}/events", params=params, timeout=8)
        if not js: break
        items = js.get("items") or []
        for ev in items:
            sp = NOVIG_LEAGUE_MAP.get(ev.get("league") or "")
            if not sp or sp not in idx.active_sports: continue
            if any(w in (ev.get("status") or "").upper() for w in ("CLOSED", "SETTLED", "CANCELED", "FINAL")): continue
            sts = ev.get("startsTs")
            if sts and (sts < min_ts_ms or sts > max_ts_ms): continue
            teams = _split_matchup_title(ev.get("description") or "")
            if not teams: continue
            ev_date = dt.datetime.fromtimestamp(sts / 1000.0, tz=UTC_TZ).astimezone(NY_TZ).date() if sts else None
            g, is_inv = idx.match(sp, teams[0], teams[1], event_date=ev_date)
            if g:
                matched[ev["eventId"]] = {"eventId": ev["eventId"], "sport": sp, "league": ev.get("league") or sp, "raw_away": teams[0], "raw_home": teams[1], "db_game": g, "is_inv": is_inv, "markets": []}
        after_c = js.get("next")
        if not after_c or len(items) < 500: break
    if not matched: return []

    eids = list(matched.keys())
    for i in range(0, len(eids), 25):
        mjs = _get_json(f"{NOVIG_BASE_URL}/markets", params={"event": ",".join(eids[i : i + 25]), "marketType": "MONEY,SPREAD,TOTAL", "limit": 500}, timeout=10)
        for m in (mjs or {}).get("items") or []:
            if m.get("eventId") in matched: matched[m["eventId"]]["markets"].append(m)

    def _ladder(ob, o_obj):
        by_p: Dict[float, List[float]] = {}
        for od in ob.get(o_obj.get("outcomeId") or "") or []:
            try:
                p, q = round(float(od.get("price") or 0), 4), float(od.get("qty") or 0) / 100.0
                if p > 0 and q > 0:
                    by_p.setdefault(p, [0.0, 0]); by_p[p][0] += q; by_p[p][1] += 1
            except Exception: continue
        if by_p: return [(p, v[0], int(v[1])) for p, v in by_p.items()]
        tb = o_obj.get("bid") or {}
        try:
            p, q = round(float(tb.get("price") or 0), 4), float(tb.get("qty") or 0) / 100.0
            return [(p, q, 1)] if (p > 0 and q > 0) else []
        except Exception: return []

    def _proc_nv(ev):
        mkts, raw_a, raw_h, g, is_inv = ev["markets"], ev["raw_away"], ev["raw_home"], ev["db_game"], ev["is_inv"]
        out = []
        def _sc(m):
            outs = m.get("outcomes") or []
            if len(outs) != 2: return -999.0
            b0, b1 = float((outs[0].get("bid") or {}).get("price") or 0), float((outs[1].get("bid") or {}).get("price") or 0)
            return -999.0 if (b0 < MIN_VALID_PRICE or b1 < MIN_VALID_PRICE or b0 + b1 < 0.50) else (b0 + b1) - 0.85 * abs(b0 - b1)

        for mk_key, mtype in (("MONEY", "moneyline"), ("SPREAD", "spread"), ("TOTAL", "total")):
            pl = [m for m in mkts if m.get("marketType") == mk_key and m.get("status") == "OPEN"]
            if not pl: continue
            bm = max(pl, key=_sc)
            if _sc(bm) < -100: continue
            outs = bm.get("outcomes") or []
            ob = (_get_json(f"{NOVIG_BASE_URL}/markets/{bm['marketId']}/book", timeout=3.5, retries=1) or {}).get("orders") or {}
            oa = oh = None; lv = None
            if mtype == "total":
                lv = float(bm["strike"]) if bm.get("strike") is not None else None
                for o in outs:
                    if (o.get("name") or "").lower().startswith("over"): oa = o
                    elif (o.get("name") or "").lower().startswith("under"): oh = o
            else:
                for i_o, o in enumerate(outs):
                    sd = _match_outcome_to_side(o.get("name") or "", raw_a, raw_h) or ("home" if i_o == 0 else "away")
                    bs = ("home" if sd == "away" else "away") if is_inv else sd
                    if bs == "away": oa = o
                    else:
                        oh = o
                        if mtype == "spread":
                            ms = re.search(r"([+-]?\d+(?:\.\d+)?)\s*$", o.get("name") or "")
                            if ms: lv = float(ms.group(1))
            if not oa or not oh: continue
            met = compute_orderbook_microstructure(_ladder(ob, oa), _ladder(ob, oh), market_type=mtype, line=lv, volume_usd=float(bm.get("volume") or 0) / 100.0)
            if met: out.append({"db_game": g, "sport": ev["sport"], "league": ev["league"], "exchange": "novig", "market_type": mtype, "metrics": met})
        return out

    out = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for chunk in pool.map(_proc_nv, [e for e in matched.values() if e["markets"]]): out.extend(chunk)
    return out


# ==============================================================================
# 5. Sharp & Benchmark Sportsbook Adapters (Pinnacle, bet365, FD, DK, Open, Circa)
# ==============================================================================

PINNACLE_BASE_URL = "https://guest.api.arcadia.pinnacle.com/0.1"
PINNACLE_SPORT_IDS = {
    "MLB": 3, "NBA": 4, "CBB": 4, "WNBA": 4,
    "NFL": 15, "CFB": 15, "NHL": 19, "UFC": 22, "SOC": 29, "TEN": 33,
}


def fetch_pinnacle_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    """
    Fetches live pre-game Moneyline, Spread, and Total odds + exact No-Vig fair probabilities
    + exact `maxRiskStake` betting limits directly from Pinnacle's Arcadia Guest API.
    """
    sids = sorted({PINNACLE_SPORT_IDS[sp] for sp in idx.active_sports if sp in PINNACLE_SPORT_IDS})
    if not sids:
        return []

    sid_to_sports: Dict[int, List[str]] = {}
    for sp in idx.active_sports:
        if sp in PINNACLE_SPORT_IDS:
            sid_to_sports.setdefault(PINNACLE_SPORT_IDS[sp], []).append(sp)

    out: List[Dict[str, Any]] = []
    for sid in sids:
        matchups = _get_json(f"{PINNACLE_BASE_URL}/sports/{sid}/matchups", params={"withSpecials": "false"}, timeout=9)
        markets = _get_json(f"{PINNACLE_BASE_URL}/sports/{sid}/markets/straight", timeout=9)
        if not isinstance(matchups, list) or not isinstance(markets, list):
            continue

        m_by_mu: Dict[int, List[Dict[str, Any]]] = {}
        for m in markets:
            if m.get("period") == 0 and not m.get("isAlternate") and m.get("type") in ("moneyline", "spread", "total"):
                m_by_mu.setdefault(int(m["matchupId"]), []).append(m)

        for mu in matchups:
            # Exclude live matchups and ALL derivative child matchups (Corners, Bookings, Tennis Games/Sets)
            if mu.get("type") != "matchup" or mu.get("isLive") or mu.get("parentId") is not None:
                continue
            mid = mu.get("id")
            if mid not in m_by_mu:
                continue
            parts = {p.get("alignment"): (p.get("name") or "").strip() for p in (mu.get("participants") or [])}
            raw_a, raw_h = parts.get("away") or "", parts.get("home") or ""
            if not raw_a or not raw_h:
                continue
            # Defense-in-depth exclusion for parenthetical derivative matchups
            if any(tag in raw_a or tag in raw_h for tag in ("(Games)", "(Sets)", "(Corners)", "(Bookings)")):
                continue

            ev_date = None
            if mu.get("startTime"):
                try:
                    ev_date = dt.datetime.fromisoformat(str(mu["startTime"]).replace("Z", "+00:00")).astimezone(NY_TZ).date()
                except Exception:
                    pass

            lg_name = (mu.get("league") or {}).get("name") or ""
            matched_game = None
            is_inv = False
            matched_sp = None
            for sp in sid_to_sports.get(sid, []):
                g, inv = idx.match(sp, raw_a, raw_h, event_date=ev_date)
                if g:
                    matched_game, is_inv, matched_sp = g, inv, sp
                    break
            if not matched_game:
                continue

            for mkt in m_by_mu[mid]:
                mtype = mkt["type"]
                prices = {p.get("designation"): p for p in (mkt.get("prices") or [])}
                lim = next((float(l["amount"]) for l in (mkt.get("limits") or []) if l.get("type") == "maxRiskStake" and l.get("amount") is not None), None)

                line_val = None
                oa = oh = od = None
                if mtype == "total":
                    p_o, p_u = prices.get("over"), prices.get("under")
                    if not p_o or not p_u: continue
                    oa, oh = int(round(float(p_o["price"]))), int(round(float(p_u["price"])))
                    line_val = float(p_o["points"]) if p_o.get("points") is not None else None
                else:
                    p_a = prices.get("home" if is_inv else "away")
                    p_h = prices.get("away" if is_inv else "home")
                    p_d = prices.get("draw")
                    if not p_a or not p_h: continue
                    oa, oh = int(round(float(p_a["price"]))), int(round(float(p_h["price"])))
                    od = int(round(float(p_d["price"]))) if p_d and p_d.get("price") is not None else None
                    if mtype == "spread" and p_h.get("points") is not None:
                        line_val = float(p_h["points"])

                nv_prob, vig_c = devig_two_way(oa, oh, od)
                if nv_prob is None:
                    continue
                out.append({
                    "db_game": matched_game, "sport": matched_sp, "league": lg_name or matched_sp,
                    "book": "pinnacle", "market_type": mtype,
                    "line": line_val, "odds_away": oa, "odds_home": oh, "odds_draw": od,
                    "novig_prob_away": nv_prob, "vig_cents": vig_c, "max_limit_usd": lim,
                    "cash_pct_away": None, "tickets_pct_away": None,
                })
    return out


AN_LEAGUE_SPECS: Dict[str, List[Tuple[str, Dict[str, str]]]] = {
    "NFL": [("nfl", {})],
    "CFB": [("ncaaf", {"division": "FBS"}), ("ncaaf", {"division": "FCS"})],
    "NBA": [("nba", {})],
    "CBB": [("ncaab", {"division": "D1"})],
    "NHL": [("nhl", {})],
    "MLB": [("mlb", {})],
    "WNBA": [("wnba", {})],
    "SOC": [("soccer", {})],
    "TEN": [("tennis", {})],
    "UFC": [("ufc", {})],
}
AN_BOOK_MAP = {
    "79": "bet365",
    "69": "fanduel",
    "68": "draftkings",
    "30": "open",
}


def fetch_action_sharp_book_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    """
    Fetches live bet365 (79), FanDuel (69), DraftKings (68), and Open (30) lines
    & no-vig fair probabilities from Action Network's free scoreboard endpoint.
    """
    out: List[Dict[str, Any]] = []
    dates_needed = sorted({g["date"].date().strftime("%Y%m%d") for g in idx.games})
    if not dates_needed:
        return []

    for sp in sorted(idx.active_sports):
        specs = AN_LEAGUE_SPECS.get(sp)
        if not specs:
            continue
        for lg_slug, extra_p in specs:
            for d_str in dates_needed:
                params = {"bookIds": "79,69,68,30", "date": d_str, **extra_p}
                js = _get_json(f"https://api.actionnetwork.com/web/v2/scoreboard/{lg_slug}", params=params, headers=AN_HEADERS, timeout=8)
                if not isinstance(js, dict):
                    continue
                for g_obj in js.get("games") or []:
                    if (g_obj.get("status") or "").lower() not in ("scheduled", "pregame", "created", ""):
                        continue
                    teams_list = g_obj.get("teams") or []
                    t_by_id = {t.get("id"): (t.get("full_name") or t.get("display_name") or "") for t in teams_list if t.get("id")}
                    raw_a = t_by_id.get(g_obj.get("away_team_id")) or ""
                    raw_h = t_by_id.get(g_obj.get("home_team_id")) or ""
                    if not raw_a or not raw_h:
                        continue
                    ev_date = None
                    if g_obj.get("start_time"):
                        try: ev_date = dt.datetime.fromisoformat(str(g_obj["start_time"]).replace("Z", "+00:00")).astimezone(NY_TZ).date()
                        except Exception: pass
                    db_g, is_inv = idx.match(sp, raw_a, raw_h, event_date=ev_date)
                    if not db_g:
                        continue

                    markets_by_book = g_obj.get("markets") or {}
                    for bid_str, bk_name in AN_BOOK_MAP.items():
                        ev_mkts = (markets_by_book.get(bid_str) or {}).get("event") or {}
                        for an_key, mtype in (("moneyline", "moneyline"), ("spread", "spread"), ("total", "total")):
                            outcomes = ev_mkts.get(an_key) or []
                            if not outcomes:
                                continue
                            oa = oh = od = None
                            lv = None
                            if mtype == "total":
                                for o in outcomes:
                                    sd = (o.get("side") or "").lower()
                                    if sd == "over":
                                        oa = o.get("odds")
                                        if o.get("value") is not None: lv = float(o["value"])
                                    elif sd == "under":
                                        oh = o.get("odds")
                            else:
                                for o in outcomes:
                                    sd = (o.get("side") or "").lower()
                                    if sd in ("draw", "tie"):
                                        od = o.get("odds")
                                    elif sd in ("away", "home"):
                                        bs = ("home" if sd == "away" else "away") if is_inv else sd
                                        if bs == "away":
                                            oa = o.get("odds")
                                        else:
                                            oh = o.get("odds")
                                            if mtype == "spread" and o.get("value") is not None:
                                                lv = float(o["value"])
                            nv_prob, vig_c = devig_two_way(oa, oh, od)
                            if nv_prob is None:
                                continue
                            out.append({
                                "db_game": db_g, "sport": sp, "league": lg_slug.upper(),
                                "book": bk_name, "market_type": mtype,
                                "line": lv, "odds_away": int(oa), "odds_home": int(oh),
                                "odds_draw": (int(od) if od is not None else None),
                                "novig_prob_away": nv_prob, "vig_cents": vig_c, "max_limit_usd": None,
                                "cash_pct_away": None, "tickets_pct_away": None,
                            })
    return out


def extract_circa_records_from_board(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    """Snapshots Circa Sports handle/tickets % directly from local `sports.data` for 2h->T0 tracking."""
    out: List[Dict[str, Any]] = []
    for g in idx.games:
        for mtype, (c_val, t_val, line_val) in (g.get("circa_splits") or {}).items():
            if c_val is None and t_val is None:
                continue
            out.append({
                "db_game": g, "sport": g["sport"], "league": g["sport"],
                "book": "circa", "market_type": mtype,
                "line": (float(line_val) if line_val is not None else None),
                "odds_away": None, "odds_home": None, "odds_draw": None,
                "novig_prob_away": None, "vig_cents": None, "max_limit_usd": None,
                "cash_pct_away": (int(round(float(c_val))) if c_val is not None else None),
                "tickets_pct_away": (int(round(float(t_val))) if t_val is not None else None),
            })
    return out


# ==============================================================================
# 6. Persistence + Rollup (Exchanges + Sharp Books + All Cross-Market Diffs)
# ==============================================================================

EX_CODE = {"kalshi": "kl", "polymarket": "pm", "matchbook": "mb", "smarkets": "sm", "novig": "nv", "prophetx": "px"}
US_EXCHANGES = {"kalshi", "novig", "prophetx"}
GLOBAL_EXCHANGES = {"polymarket", "matchbook", "smarkets"}


def _wavg(pairs: List[Tuple[float, float]]) -> Optional[float]:
    if not pairs: return None
    ws = sum(w for _, w in pairs)
    return (sum(v * w for v, w in pairs) / ws) if ws > 0 else None


def persist_all_and_rollup(
    conn,
    exchange_records: List[Dict[str, Any]],
    sharp_book_records: List[Dict[str, Any]],
    min_cash_usd: float = 0.0,
    dry_run: bool = False,
) -> Tuple[int, int, int]:
    """
    Persists exchange snapshots (`research.exchange_pregame_snapshots`) and sharp book
    snapshots (`research.sharp_book_snapshots`), then computes the unified 1-row-per-(game, market)
    summary (`research.exchange_pregame_summary`) with all 2h->T0 velocities and cross-market diffs.
    """
    ex_grouped: Dict[Tuple[str, int, str], List[Dict[str, Any]]] = {}
    for rec in exchange_records:
        g = rec["db_game"]
        ex_grouped.setdefault((g["board_table"], int(g["board_game_id"]), rec["market_type"]), []).append(rec)

    qualifying_keys: Set[Tuple[str, int, str]] = set()
    for key, recs in ex_grouped.items():
        if sum(float(r["metrics"]["cash_total_usd"]) for r in recs) >= min_cash_usd:
            qualifying_keys.add(key)

    sb_grouped: Dict[Tuple[str, int, str], List[Dict[str, Any]]] = {}
    for rec in sharp_book_records:
        g = rec["db_game"]
        key = (g["board_table"], int(g["board_game_id"]), rec["market_type"])
        sb_grouped.setdefault(key, []).append(rec)
        if min_cash_usd <= 0:
            qualifying_keys.add(key)

    if not qualifying_keys:
        return 0, 0, 0

    if dry_run:
        ex_cnt = sum(len(ex_grouped.get(k, [])) for k in qualifying_keys)
        sb_cnt = sum(len(sb_grouped.get(k, [])) for k in qualifying_keys)
        return ex_cnt, sb_cnt, len(qualifying_keys)

    ex_snaps = 0
    sb_snaps = 0
    rolled = 0

    with conn.cursor() as cur:
        # 1. Append exchange snapshots
        for key in qualifying_keys:
            b_table, b_id, mtype = key
            for rec in ex_grouped.get(key, []):
                g, m = rec["db_game"], rec["metrics"]
                cur.execute(
                    """
                    SELECT EXTRACT(EPOCH FROM (NOW() - captured_at))
                    FROM research.exchange_pregame_snapshots
                    WHERE board_table = %s AND board_game_id = %s AND exchange = %s AND market_type = %s
                    ORDER BY captured_at DESC LIMIT 1
                    """,
                    (b_table, b_id, rec["exchange"], mtype),
                )
                prev = cur.fetchone()
                if prev and prev[0] is not None and float(prev[0]) < SNAPSHOT_MIN_GAP_SEC:
                    continue
                cur.execute(
                    """
                    INSERT INTO research.exchange_pregame_snapshots (
                        game_id, tennis_game_id, board_table, board_game_id,
                        sport, league, game_date, away_team, home_team,
                        exchange, market_type, mins_to_kickoff, line,
                        bid_away, ask_away, mid_prob_away, microprice_away,
                        bid_ask_spread_cents, microprice_edge_cents,
                        near_bid_usd_away, near_bid_usd_home,
                        total_book_usd, volume_usd, cash_total_usd,
                        matched_vol_pct_away, cash_pct_away, raw_usd_pct_away,
                        orders_pct_away, cash_minus_orders_away, depth_vs_prob_diff_away,
                        bigger_cash_side, cash_signal_strength
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    """,
                    (
                        g.get("game_id"), g.get("tennis_game_id"), b_table, b_id,
                        rec["sport"], rec["league"], g["date"], g["away_team"], g["home_team"],
                        rec["exchange"], mtype, g["mins_to_kickoff"], m["line"],
                        m["bid_away"], m["ask_away"], m["mid_prob_away"], m["microprice_away"],
                        m["bid_ask_spread_cents"], m["microprice_edge_cents"],
                        m["near_bid_usd_away"], m["near_bid_usd_home"],
                        m["total_book_usd"], m["volume_usd"], m["cash_total_usd"],
                        m["matched_vol_pct_away"], m["cash_pct_away"], m["raw_usd_pct_away"],
                        m["orders_pct_away"], m["cash_minus_orders_away"], m["depth_vs_prob_diff_away"],
                        m["bigger_cash_side"], m["cash_signal_strength"],
                    ),
                )
                ex_snaps += 1

            # 2. Append sharp book snapshots (Pinnacle, bet365, FanDuel, DK, Open, Circa)
            for rec in sb_grouped.get(key, []):
                g = rec["db_game"]
                cur.execute(
                    """
                    SELECT EXTRACT(EPOCH FROM (NOW() - captured_at))
                    FROM research.sharp_book_snapshots
                    WHERE board_table = %s AND board_game_id = %s AND book = %s AND market_type = %s
                    ORDER BY captured_at DESC LIMIT 1
                    """,
                    (b_table, b_id, rec["book"], mtype),
                )
                prev = cur.fetchone()
                if prev and prev[0] is not None and float(prev[0]) < SNAPSHOT_MIN_GAP_SEC:
                    continue
                cur.execute(
                    """
                    INSERT INTO research.sharp_book_snapshots (
                        game_id, tennis_game_id, board_table, board_game_id,
                        sport, league, game_date, away_team, home_team,
                        book, market_type, mins_to_kickoff,
                        line, odds_away, odds_home, odds_draw,
                        novig_prob_away, vig_cents, max_limit_usd,
                        cash_pct_away, tickets_pct_away
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    """,
                    (
                        g.get("game_id"), g.get("tennis_game_id"), b_table, b_id,
                        rec["sport"], rec["league"], g["date"], g["away_team"], g["home_team"],
                        rec["book"], mtype, g["mins_to_kickoff"],
                        rec["line"], rec["odds_away"], rec["odds_home"], rec["odds_draw"],
                        rec["novig_prob_away"], rec["vig_cents"], rec["max_limit_usd"],
                        rec["cash_pct_away"], rec["tickets_pct_away"],
                    ),
                )
                sb_snaps += 1

            # 3. Unified rollup into `research.exchange_pregame_summary`
            cur.execute(
                """
                SELECT game_id, tennis_game_id, sport, game_date, away_team, home_team,
                       exchange, captured_at, mins_to_kickoff, line,
                       mid_prob_away, bid_ask_spread_cents, cash_total_usd,
                       matched_vol_pct_away, cash_pct_away, cash_minus_orders_away
                FROM research.exchange_pregame_snapshots
                WHERE board_table = %s AND board_game_id = %s AND market_type = %s
                ORDER BY captured_at ASC
                """,
                (b_table, b_id, mtype),
            )
            ex_hist = cur.fetchall()

            cur.execute(
                """
                SELECT game_id, tennis_game_id, sport, game_date, away_team, home_team,
                       book, captured_at, mins_to_kickoff, line,
                       odds_away, odds_home, novig_prob_away, vig_cents,
                       max_limit_usd, cash_pct_away, tickets_pct_away
                FROM research.sharp_book_snapshots
                WHERE board_table = %s AND board_game_id = %s AND market_type = %s
                ORDER BY captured_at ASC
                """,
                (b_table, b_id, mtype),
            )
            sb_hist = cur.fetchall()
            if not ex_hist and not sb_hist:
                continue

            anchor = ex_hist[0] if ex_hist else sb_hist[0]
            game_id, tennis_gid, sport, game_date, away_team, home_team = anchor[:6]

            by_ex: Dict[str, List[Any]] = {}
            for row in ex_hist: by_ex.setdefault(row[6], []).append(row)
            by_sb: Dict[str, List[Any]] = {}
            for row in sb_hist: by_sb.setdefault(row[6], []).append(row)

            all_mins = [int(r[8]) for r in ex_hist] + [int(r[8]) for r in sb_hist]
            first_mins, last_mins = max(all_mins), min(all_mins)

            cols: Dict[str, Any] = {
                "exchange_count": len(by_ex),
                "snapshot_count": len(ex_hist) + len(sb_hist),
                "first_mins_to_kickoff": first_mins,
                "last_mins_to_kickoff": last_mins,
            }

            tot_ex_cash = max_ex_cash = 0.0
            ex_line = None
            ex_line_best_cash = -1.0
            cons_c, cons_d, cons_p, first_c, first_p = [], [], [], [], []
            us_c, us_p, gl_c, gl_p = [], [], [], []
            ex_cash_vals: List[int] = []

            # Pick the primary exchange line from the highest-liquidity exchange that reports a line
            for ex_name, rows in by_ex.items():
                lr = rows[-1]
                cusd = float(lr[12] or 0.0)
                if lr[9] is not None and cusd > ex_line_best_cash:
                    ex_line_best_cash = cusd
                    ex_line = float(lr[9])

            def _same_line(l1: Optional[float], l2: Optional[float]) -> bool:
                if mtype == "moneyline":
                    return True
                return l1 is not None and l2 is not None and abs(float(l1) - float(l2)) < 0.01

            for ex_name, rows in by_ex.items():
                fr, lr = rows[0], rows[-1]
                code = EX_CODE.get(ex_name)
                if not code: continue
                lr_line = float(lr[9]) if lr[9] is not None else None
                fr_line = float(fr[9]) if fr[9] is not None else None
                pl = float(lr[10]) if lr[10] is not None else None
                pf = float(fr[10]) if fr[10] is not None else None
                sl = float(lr[11]) if lr[11] is not None else None
                cusd = float(lr[12] or 0.0)
                cl = int(lr[14]) if lr[14] is not None else None
                cf = int(fr[14]) if fr[14] is not None else None
                dl = int(lr[15]) if lr[15] is not None else None

                tot_ex_cash += cusd
                max_ex_cash = max(max_ex_cash, cusd)
                w = math.log1p(max(100.0, cusd))

                cols[f"cash_{code}"] = cl
                cols[f"prob_{code}"] = round(pl, 4) if pl is not None else None
                cols[f"cash_usd_{code}"] = round(cusd, 2)
                if code in ("kl", "pm", "nv"): cols[f"diff_{code}"] = dl
                if code == "mb": cols["matched_pct_mb"] = lr[13]
                if code != "px":
                    cols[f"spread_{code}"] = round(sl, 2) if sl is not None else None
                    cols[f"delta_cash_{code}_2h"] = (cl - cf) if (cl is not None and cf is not None and len(rows) >= 2) else None

                if cl is not None:
                    cons_c.append((float(cl), w)); ex_cash_vals.append(cl)
                    (us_c if ex_name in US_EXCHANGES else gl_c).append((float(cl), w))
                if cf is not None: first_c.append((float(cf), w))
                if dl is not None: cons_d.append((float(dl), w))
                if pl is not None and _same_line(lr_line, ex_line):
                    cons_p.append((pl, w))
                    (us_p if ex_name in US_EXCHANGES else gl_p).append((pl, w))
                if pf is not None and _same_line(fr_line, ex_line):
                    first_p.append((pf, w))

            cols["total_exchange_cash_usd"] = round(tot_ex_cash, 2)
            cols["max_single_exchange_cash_usd"] = round(max_ex_cash, 2)

            c_cash = int(round(_wavg(cons_c))) if cons_c else None
            c_diff = int(round(_wavg(cons_d))) if cons_d else None
            c_prob = round(_wavg(cons_p), 4) if cons_p else None
            f_cash = int(round(_wavg(first_c))) if first_c else None
            f_prob = round(_wavg(first_p), 4) if first_p else None

            cols["consensus_cash_away"] = c_cash
            cols["consensus_diff_away"] = c_diff
            cols["consensus_prob_away"] = c_prob
            cols["first_consensus_cash_away"] = f_cash
            cols["first_consensus_prob_away"] = f_prob

            has_traj = (first_mins - last_mins) >= 10
            d_ex_cash = (c_cash - f_cash) if (has_traj and c_cash is not None and f_cash is not None) else None
            d_ex_prob = round((c_prob - f_prob) * 100.0, 2) if (has_traj and c_prob is not None and f_prob is not None) else None
            cols["delta_cash_2h_to_t0"] = d_ex_cash
            cols["delta_prob_2h_to_t0_cents"] = d_ex_prob

            if c_cash is None or (abs(c_cash - 50) < 3 and abs(c_diff or 0) < 4): b_side = "NEUTRAL"
            elif mtype == "total": b_side = "OVER" if (c_cash - 50 + 0.3 * (c_diff or 0)) >= 0 else "UNDER"
            else: b_side = "AWAY" if (c_cash - 50 + 0.3 * (c_diff or 0)) >= 0 else "HOME"
            cols["consensus_bigger_side"] = b_side

            # Cross-exchange diffs
            kl_c, pm_c, mb_c, nv_c = cols.get("cash_kl"), cols.get("cash_pm"), cols.get("cash_mb"), cols.get("cash_nv")
            kl_p, pm_p = cols.get("prob_kl"), cols.get("prob_pm")
            cols["diff_kl_minus_pm_cash"] = (kl_c - pm_c) if (kl_c is not None and pm_c is not None) else None
            cols["diff_kl_minus_pm_prob_cents"] = round((kl_p - pm_p) * 100.0, 2) if (kl_p is not None and pm_p is not None) else None
            cols["diff_kl_minus_mb_cash"] = (kl_c - mb_c) if (kl_c is not None and mb_c is not None) else None
            cols["diff_pm_minus_mb_cash"] = (pm_c - mb_c) if (pm_c is not None and mb_c is not None) else None
            cols["diff_kl_minus_nv_cash"] = (kl_c - nv_c) if (kl_c is not None and nv_c is not None) else None

            us_cv = int(round(_wavg(us_c))) if us_c else None
            gl_cv = int(round(_wavg(gl_c))) if gl_c else None
            us_pv, gl_pv = _wavg(us_p), _wavg(gl_p)
            cols["us_cash_away"] = us_cv
            cols["global_cash_away"] = gl_cv
            cols["diff_global_minus_us_cash"] = (gl_cv - us_cv) if (gl_cv is not None and us_cv is not None) else None
            cols["diff_global_minus_us_prob_cents"] = round((gl_pv - us_pv) * 100.0, 2) if (gl_pv is not None and us_pv is not None) else None
            cols["max_exchange_cash_spread"] = (max(ex_cash_vals) - min(ex_cash_vals)) if len(ex_cash_vals) >= 2 else 0
            cols["all_exchanges_agree"] = bool(len(ex_cash_vals) >= 2 and (all(v >= 54 for v in ex_cash_vals) or all(v <= 46 for v in ex_cash_vals)))

            # Sharp book metrics (Pinnacle, bet365, FanDuel, DK, Open, Circa)
            pin_p = b365_p = fd_p = dk_p = open_p = None
            pin_line = b365_line = dk_line = open_line = None
            d_pin_p = None
            d_pin_line = None
            circa_c = None
            chosen_line = ex_line

            if "pinnacle" in by_sb:
                f_p, l_p = by_sb["pinnacle"][0], by_sb["pinnacle"][-1]
                pin_line = float(l_p[9]) if l_p[9] is not None else None
                pin_line_f = float(f_p[9]) if f_p[9] is not None else None
                if chosen_line is None and pin_line is not None: chosen_line = pin_line
                cols["pin_line"] = pin_line
                cols["pin_odds_away"] = l_p[10]
                cols["pin_odds_home"] = l_p[11]
                pin_p = float(l_p[12]) if l_p[12] is not None else None
                pin_pf = float(f_p[12]) if f_p[12] is not None else None
                cols["pin_novig_prob_away"] = round(pin_p, 4) if pin_p is not None else None
                cols["pin_vig_cents"] = l_p[13]
                cols["pin_max_limit_usd"] = l_p[14]
                if len(by_sb["pinnacle"]) >= 2 and pin_p is not None and pin_pf is not None and _same_line(pin_line, pin_line_f):
                    d_pin_p = round((pin_p - pin_pf) * 100.0, 2)
                    cols["delta_pin_prob_2h_cents"] = d_pin_p
                if len(by_sb["pinnacle"]) >= 2 and pin_line is not None and pin_line_f is not None:
                    d_pin_line = round(pin_line - pin_line_f, 2)
                    cols["delta_pin_line_2h"] = d_pin_line

            if "bet365" in by_sb:
                f_b, l_b = by_sb["bet365"][0], by_sb["bet365"][-1]
                b365_line = float(l_b[9]) if l_b[9] is not None else None
                b365_line_f = float(f_b[9]) if f_b[9] is not None else None
                cols["b365_line"] = b365_line
                b365_p = float(l_b[12]) if l_b[12] is not None else None
                b365_pf = float(f_b[12]) if f_b[12] is not None else None
                cols["b365_novig_prob_away"] = round(b365_p, 4) if b365_p is not None else None
                if len(by_sb["bet365"]) >= 2 and b365_p is not None and b365_pf is not None and _same_line(b365_line, b365_line_f):
                    cols["delta_b365_prob_2h_cents"] = round((b365_p - b365_pf) * 100.0, 2)

            if "fanduel" in by_sb:
                l_f = by_sb["fanduel"][-1]
                cols["fd_line"] = l_f[9]
                fd_p = float(l_f[12]) if l_f[12] is not None else None
                cols["fd_novig_prob_away"] = round(fd_p, 4) if fd_p is not None else None

            if "draftkings" in by_sb:
                l_d = by_sb["draftkings"][-1]
                dk_line = float(l_d[9]) if l_d[9] is not None else None
                cols["dk_line"] = dk_line
                dk_p = float(l_d[12]) if l_d[12] is not None else None
                cols["dk_novig_prob_away"] = round(dk_p, 4) if dk_p is not None else None

            if "open" in by_sb:
                l_o = by_sb["open"][-1]
                open_line = float(l_o[9]) if l_o[9] is not None else None
                cols["open_line"] = open_line
                open_p = float(l_o[12]) if l_o[12] is not None else None
                cols["open_novig_prob_away"] = round(open_p, 4) if open_p is not None else None

            if "circa" in by_sb:
                f_ci, l_ci = by_sb["circa"][0], by_sb["circa"][-1]
                circa_c = int(l_ci[15]) if l_ci[15] is not None else None
                circa_t = int(l_ci[16]) if l_ci[16] is not None else None
                circa_cf = int(f_ci[15]) if f_ci[15] is not None else None
                cols["circa_cash_away"] = circa_c
                cols["circa_tickets_away"] = circa_t
                cols["circa_diff_away"] = (circa_c - circa_t) if (circa_c is not None and circa_t is not None) else None
                if len(by_sb["circa"]) >= 2 and circa_c is not None and circa_cf is not None:
                    cols["delta_circa_cash_2h"] = circa_c - circa_cf

            cols["line"] = chosen_line

            # Exchange vs. Sharp Books (Pinnacle / bet365 / DK / Open / Circa) diffs
            # For spread/total, only compute probability diffs when comparing identical lines.
            cols["diff_ex_minus_pin_prob_cents"] = round((c_prob - pin_p) * 100.0, 2) if (c_prob is not None and pin_p is not None and _same_line(ex_line, pin_line)) else None
            cols["diff_ex_minus_b365_prob_cents"] = round((c_prob - b365_p) * 100.0, 2) if (c_prob is not None and b365_p is not None and _same_line(ex_line, b365_line)) else None
            cols["diff_pin_minus_dk_prob_cents"] = round((pin_p - dk_p) * 100.0, 2) if (pin_p is not None and dk_p is not None and _same_line(pin_line, dk_line)) else None
            cols["diff_pin_minus_open_prob_cents"] = round((pin_p - open_p) * 100.0, 2) if (pin_p is not None and open_p is not None and _same_line(pin_line, open_line)) else None
            cols["diff_ex_minus_circa_cash"] = (c_cash - circa_c) if (c_cash is not None and circa_c is not None) else None

            # Pinnacle steam direction (+ = toward AWAY/OVER, - = toward HOME/UNDER)
            pin_steam_dir = 0.0
            if d_pin_line is not None and abs(d_pin_line) >= 0.25:
                pin_steam_dir = d_pin_line  # Spread: home line rising (-3.5 -> -3.0, +0.5) = steam on AWAY; Total: line rising = steam on OVER
            elif d_pin_p is not None and abs(d_pin_p) >= 0.8:
                pin_steam_dir = d_pin_p

            cols["ex_and_pin_steam_agree"] = bool(
                pin_steam_dir != 0.0 and (
                    (d_ex_prob is not None and abs(d_ex_prob) >= 0.8 and (pin_steam_dir * d_ex_prob > 0))
                    or (d_ex_cash is not None and abs(d_ex_cash) >= 6 and (pin_steam_dir * d_ex_cash > 0))
                )
            )
            cols["ex_and_circa_agree"] = bool(
                c_cash is not None and circa_c is not None and (
                    (c_cash >= 54 and circa_c >= 54) or (c_cash <= 46 and circa_c <= 46)
                )
            )

            base_cols = ["game_id", "tennis_game_id", "board_table", "board_game_id", "sport", "game_date", "away_team", "home_team", "market_type"]
            base_vals = [game_id, tennis_gid, b_table, b_id, sport, game_date, away_team, home_team, mtype]
            dyn_cols = list(cols.keys())
            dyn_vals = [cols[k] for k in dyn_cols]
            all_c = base_cols + dyn_cols
            upd = ", ".join(
                [f"{c} = EXCLUDED.{c}" for c in all_c if c not in ("board_table", "board_game_id", "market_type")]
                + ["updated_at = CURRENT_TIMESTAMP"]
            )
            cur.execute(
                f"""
                INSERT INTO research.exchange_pregame_summary ({", ".join(all_c)})
                VALUES ({", ".join(["%s"] * len(all_c))})
                ON CONFLICT (board_table, board_game_id, market_type)
                DO UPDATE SET {upd};
                """,
                base_vals + dyn_vals,
            )
            rolled += 1

    return ex_snaps, sb_snaps, rolled


# ==============================================================================
# 7. Built-In Multi-Tier EV & Sharp-Book Diff Grader (`--grade`)
# ==============================================================================

def run_grader(conn, min_cash_usd: Optional[float] = None) -> None:
    """
    Evaluates finalized games in `research.exchange_pregame_summary` across volume tiers
    (All, >=$25k, >=$50k, >=$100k, >=$250k) for standalone exchanges, 2h->T0 steam,
    cross-exchange diffs, and Exchange vs. Pinnacle / bet365 / Circa / DK diffs.
    """
    tiers = [min_cash_usd] if (min_cash_usd is not None and min_cash_usd > 0) else [0.0, 25000.0, 50000.0, 100000.0, 250000.0]

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.sport, s.market_type, s.line, COALESCE(s.total_exchange_cash_usd, 0),
                   s.cash_kl, s.cash_pm, s.cash_mb, s.cash_sm, s.cash_nv,
                   s.consensus_cash_away, s.consensus_prob_away,
                   s.delta_cash_2h_to_t0, s.delta_prob_2h_to_t0_cents,
                   s.diff_kl_minus_pm_cash, s.diff_global_minus_us_cash, s.diff_global_minus_us_prob_cents,
                   s.all_exchanges_agree,
                   s.pin_line, s.pin_novig_prob_away, s.delta_pin_prob_2h_cents,
                   s.diff_ex_minus_pin_prob_cents, s.diff_ex_minus_b365_prob_cents,
                   s.diff_pin_minus_dk_prob_cents, s.diff_pin_minus_open_prob_cents,
                   s.circa_cash_away, s.ex_and_pin_steam_agree, s.ex_and_circa_agree,
                   d.away_score, d.home_score, d.line_spread_dk, d.line_total_dk, d.cash_dk,
                   s.delta_pin_line_2h
            FROM research.exchange_pregame_summary s
            JOIN sports.data d ON d.id = s.game_id
            WHERE d.is_final IS TRUE AND d.away_score IS NOT NULL AND d.home_score IS NOT NULL
            """
        )
        all_rows = cur.fetchall()

    print(f"\n📊 [Exchange + Sharp Book Research Grader] Total Finalized Markets Recorded: {len(all_rows)}")
    if not all_rows:
        print("  No finalized markets recorded in research.exchange_pregame_summary yet.")
        return

    def _outcome(mtype: str, away_pick: bool, a_sc: float, h_sc: float, line_ex, pin_line, sp_dk, tot_dk) -> Optional[bool]:
        if mtype == "moneyline":
            if a_sc == h_sc: return None
            return (a_sc > h_sc) if away_pick else (h_sc > a_sc)
        if mtype == "spread":
            ln = pin_line if pin_line is not None else (line_ex if line_ex is not None else sp_dk)
            if ln is None: return None
            margin = h_sc + float(ln) - a_sc
            if margin == 0: return None
            return (margin < 0) if away_pick else (margin > 0)
        if mtype == "total":
            ln = pin_line if pin_line is not None else (line_ex if line_ex is not None else tot_dk)
            if ln is None: return None
            tot = a_sc + h_sc
            if tot == float(ln): return None
            return (tot > float(ln)) if away_pick else (tot < float(ln))
        return None

    tests = [
        ("Standalone: Kalshi Cash >= 56%",               lambda r: None if r[4] is None or abs(r[4] - 50) < 6 else (r[4] > 50)),
        ("Standalone: Polymarket Cash >= 56%",           lambda r: None if r[5] is None or abs(r[5] - 50) < 6 else (r[5] > 50)),
        ("Standalone: Matchbook Cash >= 56%",            lambda r: None if r[6] is None or abs(r[6] - 50) < 6 else (r[6] > 50)),
        ("Standalone: Novig Cash >= 56%",                lambda r: None if r[8] is None or abs(r[8] - 50) < 6 else (r[8] > 50)),
        ("Standalone: Exchange Consensus >= 56%",        lambda r: None if r[9] is None or abs(r[9] - 50) < 6 else (r[9] > 50)),
        ("Agreement: All Exchanges Agree (>=54%)",       lambda r: None if not r[16] or r[9] is None else (r[9] > 50)),
        ("2h->T0 Steam: Exchange Cash |dCash|>=8%",      lambda r: None if r[11] is None or abs(r[11]) < 8 else (r[11] > 0)),
        ("2h->T0 Steam: Exchange Prob |dProb|>=2c",      lambda r: None if r[12] is None or abs(float(r[12])) < 2.0 else (float(r[12]) > 0)),
        ("2h->T0 Steam: Pinnacle Prob/Line Steam",       lambda r: (float(r[32]) > 0) if (r[32] is not None and abs(float(r[32])) >= 0.5) else (None if r[19] is None or abs(float(r[19])) < 1.5 else (float(r[19]) > 0))),
        ("2h->T0 Steam: Exchange + Pinnacle Agree",      lambda r: None if not r[25] else ((float(r[32]) > 0) if (r[32] is not None and abs(float(r[32])) >= 0.25) else (None if r[19] is None else (float(r[19]) > 0)))),
        ("Diff: Global vs US Cash (|diff|>=15%)",        lambda r: None if r[14] is None or abs(r[14]) < 15 else (r[14] > 0)),
        ("Diff: Kalshi vs Polymarket (|diff|>=15%)",     lambda r: None if r[13] is None or abs(r[13]) < 15 else (r[13] > 0)),
        ("Sharp Diff: Exchange > Pinnacle (>=1.5c)",     lambda r: None if r[20] is None or abs(float(r[20])) < 1.5 else (float(r[20]) > 0)),
        ("Sharp Diff: Pinnacle > Exchange (>=1.5c)",     lambda r: None if r[20] is None or abs(float(r[20])) < 1.5 else (float(r[20]) < 0)),
        ("Sharp Diff: Exchange > bet365 (>=1.5c)",       lambda r: None if r[21] is None or abs(float(r[21])) < 1.5 else (float(r[21]) > 0)),
        ("Sharp Diff: Pinnacle > DK Retail (>=1.5c)",    lambda r: None if r[22] is None or abs(float(r[22])) < 1.5 else (float(r[22]) > 0)),
        ("Sharp Diff: Pinnacle vs Opener (>=2.0c)",      lambda r: None if r[23] is None or abs(float(r[23])) < 2.0 else (float(r[23]) > 0)),
        ("Sharp Combo: Exchange Cash + Circa Agree",     lambda r: None if not r[26] or r[9] is None else (r[9] > 50)),
        ("Diff: Exchange Consensus vs DK Public",        lambda r: None if r[9] is None or r[31] is None or abs(r[9] - int(r[31])) < 15 else (r[9] > int(r[31]))),
    ]

    for tier in tiers:
        sub = [r for r in all_rows if float(r[3]) >= tier]
        if not sub:
            continue
        lbl_tier = "ALL VOLUMES" if tier <= 0 else f"EXCHANGE CASH >= ${tier:,.0f}"
        print(f"\n--- Tier: {lbl_tier} ({len(sub)} graded markets) ---")
        for label, fn in tests:
            by_m = {"moneyline": [0, 0], "spread": [0, 0], "total": [0, 0]}
            for r in sub:
                pick_a = fn(r)
                if pick_a is None: continue
                won = _outcome(r[1], pick_a, float(r[27]), float(r[28]), r[2], r[17], r[29], r[30])
                if won is None: continue
                by_m[r[1]][1] += 1
                if won: by_m[r[1]][0] += 1
            tw, tn = sum(v[0] for v in by_m.values()), sum(v[1] for v in by_m.values())
            if tn == 0: continue
            ml_s = f"{by_m['moneyline'][0]}-{by_m['moneyline'][1]-by_m['moneyline'][0]}"
            sp_s = f"{by_m['spread'][0]}-{by_m['spread'][1]-by_m['spread'][0]}"
            to_s = f"{by_m['total'][0]}-{by_m['total'][1]-by_m['total'][0]}"
            print(f"  {label:44s} | ALL: {tw:3d}/{tn:3d} ({100.0*tw/tn:5.1f}%) | ML {ml_s:7s} | SP {sp_s:7s} | TOT {to_s:7s}")


# ==============================================================================
# 8. CLI Entrypoint
# ==============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Non-replicated 2h->T0 multi-exchange orderbook + sharp sportsbook (Pinnacle, bet365, FD, DK, Open, Circa) research tracker."
    )
    parser.add_argument("--window-minutes", type=int, default=125, help="Minutes ahead of kickoff to poll (default: 125 = 2h -> T-0)")
    parser.add_argument("--min-cash-usd", type=float, default=0.0, help="Minimum combined exchange cash USD to persist (default: 0 = record all, filter during --grade)")
    parser.add_argument("--sport", type=str, default=None, help="Optional comma-separated sport filter (e.g. NFL,NBA,NHL,CBB,TEN,SOC)")
    parser.add_argument("--exchange", type=str, default="all", help="Comma-separated exchanges: kalshi,polymarket,matchbook,smarkets,novig (default: all)")
    parser.add_argument("--skip-sharp-books", action="store_true", help="Skip Pinnacle/bet365/FD/DK/Open/Circa sharp book capture")
    parser.add_argument("--grade", action="store_true", help="Grade finalized markets across volume tiers and exit")
    parser.add_argument("--dry-run", action="store_true", help="Run without writing to PostgreSQL")
    args = parser.parse_args()

    conn = get_db_connection()
    if not args.dry_run:
        ensure_research_tables(conn)

    if args.grade:
        run_grader(conn, min_cash_usd=(args.min_cash_usd if args.min_cash_usd > 0 else None))
        conn.close()
        return

    target_sports = {s.strip().upper() for s in args.sport.split(",") if s.strip()} if args.sport else None
    req_ex = (
        {"kalshi", "polymarket", "matchbook", "smarkets", "novig"}
        if args.exchange.lower() == "all"
        else {e.strip().lower() for e in args.exchange.split(",") if e.strip()}
    )

    cur = conn.cursor()
    resolver = CoversTeamResolver(cur)
    idx = WindowGameIndex(cur, resolver, window_minutes=args.window_minutes, target_sports=target_sports)

    if not idx.games:
        print(f"⏭️ [Exchange+Sharp Research] 0 pre-game board matches starting within next {args.window_minutes}m. Exiting cleanly (0 API calls).")
        cur.close()
        conn.close()
        return

    print(
        f"📡 [Exchange+Sharp Research] {len(idx.games)} pre-game matches in next {args.window_minutes}m "
        f"(sports={','.join(sorted(idx.active_sports))}, min_cash=${args.min_cash_usd:,.0f})..."
    )

    all_ex_records: List[Dict[str, Any]] = []
    all_sb_records: List[Dict[str, Any]] = []

    ex_adapters = [
        ("kalshi", fetch_kalshi_records),
        ("polymarket", fetch_polymarket_records),
        ("matchbook", fetch_matchbook_records),
        ("smarkets", fetch_smarkets_records),
        ("novig", fetch_novig_records),
    ]
    sb_adapters = [] if args.skip_sharp_books else [
        ("pinnacle", fetch_pinnacle_records),
        ("action_books", fetch_action_sharp_book_records),
    ]

    with ThreadPoolExecutor(max_workers=7) as pool:
        futs = {}
        for name, fn in ex_adapters:
            if name in req_ex:
                futs[pool.submit(fn, idx)] = ("ex", name)
        for name, fn in sb_adapters:
            futs[pool.submit(fn, idx)] = ("sb", name)

        for fut in as_completed(futs):
            kind, name = futs[fut]
            try:
                recs = fut.result()
                if kind == "ex":
                    print(f"  ✅ [EX:{name.upper():10s}] Matched {len(recs)} orderbook markets.")
                    all_ex_records.extend(recs)
                else:
                    print(f"  ✅ [BK:{name.upper():12s}] Matched {len(recs)} sharp/benchmark book lines.")
                    all_sb_records.extend(recs)
            except Exception as exc:
                print(f"  ⚠️ [{name.upper():12s}] Adapter error: {exc}")

    if not args.skip_sharp_books:
        circa_recs = extract_circa_records_from_board(idx)
        if circa_recs:
            print(f"  ✅ [BK:CIRCA_DB    ] Captured {len(circa_recs)} local Circa split ticks.")
            all_sb_records.extend(circa_recs)

    ex_cnt, sb_cnt, rolled = persist_all_and_rollup(
        conn, all_ex_records, all_sb_records, min_cash_usd=args.min_cash_usd, dry_run=args.dry_run
    )
    if args.dry_run:
        print(
            f"🧪 [Exchange+Sharp Research DRY RUN] Would append {ex_cnt} exchange + {sb_cnt} sharp-book snapshot(s) "
            f"across {rolled} game-market(s) (no DB writes)."
        )
    else:
        print(
            f"💾 [Exchange+Sharp Research] Appended {ex_cnt} exchange + {sb_cnt} sharp-book snapshot(s) "
            f"across {rolled} game-market(s) into local non-replicated research.* tables."
        )

    # Preview top liquid markets with Exchange vs. Pinnacle / bet365 / Circa comparison
    by_gm_ex: Dict[Tuple[str, int, str], List[Dict[str, Any]]] = {}
    for rec in all_ex_records:
        g = rec["db_game"]
        by_gm_ex.setdefault((g["board_table"], g["board_game_id"], rec["market_type"]), []).append(rec)

    by_gm_sb: Dict[Tuple[str, int, str], Dict[str, Dict[str, Any]]] = {}
    for rec in all_sb_records:
        g = rec["db_game"]
        by_gm_sb.setdefault((g["board_table"], g["board_game_id"], rec["market_type"]), {})[rec["book"]] = rec

    ranked = sorted(
        [(sum(float(r["metrics"]["cash_total_usd"]) for r in recs), k, recs) for k, recs in by_gm_ex.items()],
        key=lambda x: x[0],
        reverse=True,
    )
    if ranked:
        print("\n" + "=" * 124)
        print("🔥 TOP LIQUID PRE-GAME MARKETS — EXCHANGES vs. PINNACLE / BET365 / FANDUEL / CIRCA")
        print("=" * 124)
        for tot_c, key, recs in ranked[:18]:
            g = recs[0]["db_game"]
            mtype = recs[0]["market_type"].upper()
            ex_parts = [
                f"{EX_CODE.get(r['exchange'], r['exchange'][:2]).upper()}:{r['metrics']['cash_pct_away']}%({r['metrics']['mid_prob_away']*100:.1f}c,${r['metrics']['cash_total_usd']/1000:.0f}k)"
                for r in sorted(recs, key=lambda x: x["exchange"])
            ]
            sbs = by_gm_sb.get(key, {})
            sb_parts = []
            if "pinnacle" in sbs:
                pr = sbs["pinnacle"]
                ln_s = f"[{pr['line']:g}]" if (mtype != "MONEYLINE" and pr.get("line") is not None) else ""
                lim_s = f",lim${int(pr['max_limit_usd'])}" if pr.get("max_limit_usd") else ""
                sb_parts.append(f"PIN{ln_s}:{pr['novig_prob_away']*100:.1f}c({pr['odds_away']:+d}/{pr['odds_home']:+d}{lim_s})")
            if "bet365" in sbs:
                sb_parts.append(f"B365:{sbs['bet365']['novig_prob_away']*100:.1f}c")
            if "fanduel" in sbs:
                sb_parts.append(f"FD:{sbs['fanduel']['novig_prob_away']*100:.1f}c")
            if "circa" in sbs and sbs["circa"].get("cash_pct_away") is not None:
                sb_parts.append(f"CIRCA:{sbs['circa']['cash_pct_away']}%cash")
            sb_str = " | " + " ".join(sb_parts) if sb_parts else ""
            print(
                f"  T-{g['mins_to_kickoff']:3d}m | #{g['board_game_id']} [{g['sport']:3s}] {g['away_team']} @ {g['home_team']} | "
                f"{mtype:9s} | Ex$=${tot_c:,.0f} | {' '.join(ex_parts)}{sb_str}"
            )
        print("=" * 124)

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
