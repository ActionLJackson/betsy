#!/usr/bin/env python3
"""
update_exchange_orderbooks.py

Lightweight, non-replicated high-volume (`>=$100k` cash) pre-game (`2h -> T-0`)
multi-exchange orderbook microstructure & cross-exchange diffing tracker.

Tracks the 5+ biggest accessible sports prediction & betting exchanges:
  1. Kalshi     (kl) - US CFTC-regulated prediction exchange (REST v2 orderbooks + volume)
  2. Polymarket (pm) - Global crypto CLOB prediction exchange (Gamma + CLOB /book + volume)
  3. Matchbook  (mb) - Global sharp Back/Lay betting exchange (Back/Lay depth + exact per-runner matched USD volume)
  4. Smarkets   (sm) - UK/EU Back/Lay betting exchange (v3 single_event quotes + volumes)
  5. Novig      (nv) - US peer-to-peer sports exchange (v3 public orderbook + individual order counts)
  6. ProphetX   (px) - Optional authenticated partner/MM feed (enabled automatically if PROPHETX_* env vars set)

Key Performance & Safety Guarantees:
  - Writes EXCLUSIVELY to the local non-replicated `research` PostgreSQL schema:
      * `research.exchange_pregame_snapshots` (time-series snapshots from T-2h to T-0)
      * `research.exchange_pregame_summary`   (1-row-per-(game, market) rollup with T-0 closes,
                                               2h->T0 velocity deltas, and cross-exchange diffs)
  - Because `betsy_data_pub` only publishes `sports` and `temp`, this produces ZERO logical
    replication WAL traffic, ZERO SSH tunnel load, and ZERO Lightsail web server impact.
  - Pre-filters `sports.data` / `sports.tennis` FIRST to games strictly in `[now, now + 125m]`
    that have NOT kicked off (`T-0` freeze, `grace_minutes=0`). Exits in <0.1s with 0 HTTP calls
    when no games are starting within 2 hours.
  - Only persists game-markets meeting `--min-cash-usd` (default: $100,000 combined exchange cash/volume).

Usage:
    python update_exchange_orderbooks.py                           # Standard 2h->T0, >=$100k poll
    python update_exchange_orderbooks.py --window-minutes 1440     # Test scan over next 24h
    python update_exchange_orderbooks.py --min-cash-usd 100000     # Explicit $100k cash gate
    python update_exchange_orderbooks.py --grade                   # Evaluate predictive value & diffs on final games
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

# Force IPv4 to avoid macOS IPv6 TLS handshake timeouts against exchange APIs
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

MIN_VALID_PRICE = 0.025        # Ignore 1c-2c stub orders
NEAR_TOUCH_BAND = 0.12         # Resting bids within 12c of best bid
DECAY_LAMBDA = 18.0            # Exponential distance decay exp(-18 * (best_bid - p))
GBP_TO_USD_APPROX = 1.27       # Approximate GBP->USD for Smarkets liquidity weighting
SNAPSHOT_MIN_GAP_SEC = 540     # Minimum 9m between appended time-series rows for same game+exchange+market

_HTTP_SESSION = requests.Session()
_HTTP_ADAPTER = HTTPAdapter(pool_connections=24, pool_maxsize=24)
_HTTP_SESSION.mount("https://", _HTTP_ADAPTER)
_HTTP_SESSION.mount("http://", _HTTP_ADAPTER)


def _get_json(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 5.0,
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
    Creates the dedicated non-replicated `research` schema and its two lean tables.
    `betsy_data_pub` only publishes `sports` and `temp`, so `research.*` never
    triggers logical replication or touches the Lightsail web replica.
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
                cash_kl INTEGER,
                diff_kl INTEGER,
                prob_kl NUMERIC(6,4),
                spread_kl NUMERIC(6,2),
                cash_usd_kl NUMERIC(14,2),
                delta_cash_kl_2h INTEGER,

                -- Polymarket (pm)
                cash_pm INTEGER,
                diff_pm INTEGER,
                prob_pm NUMERIC(6,4),
                spread_pm NUMERIC(6,2),
                cash_usd_pm NUMERIC(14,2),
                delta_cash_pm_2h INTEGER,

                -- Matchbook (mb)
                cash_mb INTEGER,
                matched_pct_mb INTEGER,
                prob_mb NUMERIC(6,4),
                spread_mb NUMERIC(6,2),
                cash_usd_mb NUMERIC(14,2),
                delta_cash_mb_2h INTEGER,

                -- Smarkets (sm)
                cash_sm INTEGER,
                prob_sm NUMERIC(6,4),
                spread_sm NUMERIC(6,2),
                cash_usd_sm NUMERIC(14,2),
                delta_cash_sm_2h INTEGER,

                -- Novig (nv)
                cash_nv INTEGER,
                diff_nv INTEGER,
                prob_nv NUMERIC(6,4),
                spread_nv NUMERIC(6,2),
                cash_usd_nv NUMERIC(14,2),
                delta_cash_nv_2h INTEGER,

                -- ProphetX (px)
                cash_px INTEGER,
                prob_px NUMERIC(6,4),
                cash_usd_px NUMERIC(14,2),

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
    from `sports.data` (and `sports.tennis`) once per run and performs zero-SQL
    in-memory team/player matching across all exchange adapters.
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
        self.active_sports: Set[str] = set()
        self._load(cur, target_sports)

    def _load(self, cur, target_sports: Optional[Set[str]]) -> None:
        end_et = self.now_et + dt.timedelta(minutes=self.window_minutes)
        for tbl in ("data", "tennis"):
            try:
                cur.execute(
                    f"""
                    SELECT id, UPPER(sport), date, away_team, home_team, status, is_final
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
                    gid, sp, gdt, away, home, status, is_final = r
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
                    }
                    self.games.append(entry)
                    self.by_sport.setdefault(sp_norm, []).append(entry)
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
# 4. Exchange Adapter 1: KALSHI
# ==============================================================================

KALSHI_BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_SERIES_SPECS: List[Tuple[str, str, str, str]] = [
    ("KXNFLGAME", "NFL", "NFL", "moneyline"),
    ("KXNFLSPREAD", "NFL", "NFL", "spread"),
    ("KXNFLTOTAL", "NFL", "NFL", "total"),
    ("KXNCAAFGAME", "CFB", "NCAAF", "moneyline"),
    ("KXNCAAFSPREAD", "CFB", "NCAAF", "spread"),
    ("KXNCAAFTOTAL", "CFB", "NCAAF", "total"),
    ("KXNBAGAME", "NBA", "NBA", "moneyline"),
    ("KXNBASPREAD", "NBA", "NBA", "spread"),
    ("KXNBATOTAL", "NBA", "NBA", "total"),
    ("KXNCAAMBGAME", "CBB", "NCAAB", "moneyline"),
    ("KXNCAAMBSPREAD", "CBB", "NCAAB", "spread"),
    ("KXNCAAMBTOTAL", "CBB", "NCAAB", "total"),
    ("KXNHLGAME", "NHL", "NHL", "moneyline"),
    ("KXNHLSPREAD", "NHL", "NHL", "spread"),
    ("KXNHLTOTAL", "NHL", "NHL", "total"),
    ("KXMLBGAME", "MLB", "MLB", "moneyline"),
    ("KXWNBAGAME", "WNBA", "WNBA", "moneyline"),
    ("KXATPMATCH", "TEN", "ATP", "moneyline"),
    ("KXATPCHALLENGERMATCH", "TEN", "ATP Challenger", "moneyline"),
    ("KXWTAMATCH", "TEN", "WTA", "moneyline"),
    ("KXWTACHALLENGERMATCH", "TEN", "WTA Challenger", "moneyline"),
    ("KXEPLGAME", "SOC", "EPL", "moneyline"),
    ("KXEPLSPREAD", "SOC", "EPL", "spread"),
    ("KXEPLTOTAL", "SOC", "EPL", "total"),
    ("KXUCLGAME", "SOC", "UCL", "moneyline"),
    ("KXLALIGAGAME", "SOC", "LaLiga", "moneyline"),
    ("KXSERIEAGAME", "SOC", "Serie A", "moneyline"),
    ("KXBUNDESLIGAGAME", "SOC", "Bundesliga", "moneyline"),
    ("KXLIGUE1GAME", "SOC", "Ligue 1", "moneyline"),
    ("KXMLSGAME", "SOC", "MLS", "moneyline"),
    ("KXLIGAMXGAME", "SOC", "Liga MX", "moneyline"),
    ("KXUFCFIGHT", "UFC", "UFC", "moneyline"),
]
MONTH_MAP = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


def _parse_kalshi_date(ticker: str) -> Optional[dt.date]:
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})", ticker or "")
    if not m:
        return None
    mo = MONTH_MAP.get(m.group(2).upper())
    if not mo:
        return None
    try:
        return dt.date(2000 + int(m.group(1)), mo, int(m.group(3)))
    except ValueError:
        return None


def _kalshi_rungs(levels: List[Any]) -> List[Tuple[float, float, int]]:
    out = []
    for lv in levels or []:
        if isinstance(lv, (list, tuple)) and len(lv) >= 2:
            try:
                p, q = float(lv[0]), float(lv[1])
                if p > 0 and q > 0:
                    out.append((p, q, 1))
            except Exception:
                continue
    return out


def fetch_kalshi_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    tasks: Dict[Tuple[str, int, str], Dict[str, Any]] = {}
    for st, sport, league, mtype in KALSHI_SERIES_SPECS:
        if sport not in idx.active_sports:
            continue
        js = _get_json(
            f"{KALSHI_BASE_URL}/events",
            params={"series_ticker": st, "status": "open", "with_nested_markets": "true", "limit": 100},
            timeout=8,
        )
        if not js:
            continue
        for ev in js.get("events") or []:
            teams = _split_matchup_title(ev.get("title") or "")
            if not teams:
                continue
            ev_date = _parse_kalshi_date(ev.get("event_ticker") or "")
            g, is_inv = idx.match(sport, teams[0], teams[1], event_date=ev_date)
            if not g:
                continue
            mkts = ev.get("markets") or []
            if not mkts:
                continue
            tasks[(g["board_table"], g["board_game_id"], mtype)] = {
                "sport": sport, "league": league, "market_type": mtype,
                "raw_away": teams[0], "raw_home": teams[1],
                "db_game": g, "is_inv": is_inv, "markets": mkts,
            }

    if not tasks:
        return []

    def _run_task(t: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        mtype, mkts = t["market_type"], t["markets"]
        raw_a, raw_h, g, is_inv = t["raw_away"], t["raw_home"], t["db_game"], t["is_inv"]

        def _mid_dist(m):
            try:
                yb, ya = float(m.get("yes_bid_dollars") or 0), float(m.get("yes_ask_dollars") or 1)
                return 999.0 if (yb <= 0.02 and ya >= 0.98) else abs((yb + ya) / 2.0 - 0.50)
            except Exception:
                return 999.0

        if mtype == "moneyline":
            away_m = home_m = None
            for m in mkts:
                sub = (m.get("yes_sub_title") or m.get("title") or "").strip()
                if sub.lower() in ("tie", "draw", "tie is the result"):
                    continue
                side = _match_outcome_to_side(sub, raw_a, raw_h)
                if not side:
                    continue
                bs = ("home" if side == "away" else "away") if is_inv else side
                if bs == "away":
                    away_m = m
                else:
                    home_m = m
            if not away_m or not home_m:
                return None
            ob_a = (_get_json(f"{KALSHI_BASE_URL}/markets/{away_m['ticker']}/orderbook") or {}).get("orderbook_fp") or {}
            ob_h = (_get_json(f"{KALSHI_BASE_URL}/markets/{home_m['ticker']}/orderbook") or {}).get("orderbook_fp") or {}
            ba = _kalshi_rungs(ob_a.get("yes_dollars") or [])
            bh = _kalshi_rungs(ob_h.get("yes_dollars") or [])
            na = _kalshi_rungs(ob_a.get("no_dollars") or [])
            nh = _kalshi_rungs(ob_h.get("no_dollars") or [])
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
                        agg[p][0] += q
                        agg[p][1] += c
                    if dst_name == "a":
                        ba = [(p, v[0], int(v[1])) for p, v in agg.items()]
                    else:
                        bh = [(p, v[0], int(v[1])) for p, v in agg.items()]
            vol = float(away_m.get("volume_fp") or 0) + float(home_m.get("volume_fp") or 0)
            metrics = compute_orderbook_microstructure(
                ba, bh, market_type="moneyline", volume_usd=vol,
                ask_away_override=ask_a, ask_home_override=ask_h, is_three_way=is_soc,
            )
            return {"db_game": g, "sport": t["sport"], "league": t["league"], "exchange": "kalshi", "market_type": "moneyline", "metrics": metrics} if metrics else None

        best_m = min(mkts, key=_mid_dist)
        if _mid_dist(best_m) > 500:
            return None
        ob = (_get_json(f"{KALSHI_BASE_URL}/markets/{best_m['ticker']}/orderbook") or {}).get("orderbook_fp") or {}
        yr = _kalshi_rungs(ob.get("yes_dollars") or [])
        nr = _kalshi_rungs(ob.get("no_dollars") or [])
        vol = float(best_m.get("volume_fp") or 0)
        strike = best_m.get("floor_strike")

        if mtype == "total":
            line_val = float(strike) if strike is not None else None
            metrics = compute_orderbook_microstructure(yr, nr, market_type="total", line=line_val, volume_usd=vol)
        else:
            sub = (best_m.get("yes_sub_title") or best_m.get("title") or "").strip()
            tp = re.sub(r"\s+wins by over.*$", "", sub, flags=re.IGNORECASE).strip()
            side = _match_outcome_to_side(tp, raw_a, raw_h) or "home"
            by = ("home" if side == "away" else "away") if is_inv else side
            line_val = (-float(strike) if by == "home" else float(strike)) if strike is not None else None
            metrics = compute_orderbook_microstructure(
                yr if by == "away" else nr, nr if by == "away" else yr,
                market_type="spread", line=line_val, volume_usd=vol,
            )
        return {"db_game": g, "sport": t["sport"], "league": t["league"], "exchange": "kalshi", "market_type": mtype, "metrics": metrics} if metrics else None

    out = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for res in pool.map(_run_task, tasks.values()):
            if res:
                out.append(res)
    return out


# ==============================================================================
# 5. Exchange Adapter 2: POLYMARKET
# ==============================================================================

POLY_GAMMA_URL = "https://gamma-api.polymarket.com"
POLY_CLOB_URL = "https://clob.polymarket.com"
POLY_SERIES_SPECS: List[Tuple[int, str, str]] = [
    (12185, "NFL", "NFL"), (12756, "CFB", "NCAAF"),
    (10345, "NBA", "NBA"), (10470, "CBB", "NCAAB"), (10105, "WNBA", "WNBA"),
    (10346, "NHL", "NHL"),
    (10365, "TEN", "ATP"), (10366, "TEN", "WTA"), (12826, "TEN", "Davis Cup"),
    (10188, "SOC", "EPL"), (10204, "SOC", "UCL"), (10193, "SOC", "LaLiga"),
    (10292, "SOC", "Super Lig"), (10286, "SOC", "Eredivisie"),
    (10355, "SOC", "EFL Championship"), (10189, "SOC", "MLS"),
    (38, "UFC", "UFC"),
]


def fetch_polymarket_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    now_utc = dt.datetime.now(UTC_TZ)
    min_iso = (now_utc - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    buckets: Dict[Tuple[str, int], Dict[str, Any]] = {}

    for sid, sport, league in POLY_SERIES_SPECS:
        if sport not in idx.active_sports:
            continue
        events = _get_json(
            f"{POLY_GAMMA_URL}/events",
            params={"active": "true", "closed": "false", "series_id": sid, "end_date_min": min_iso, "limit": 100},
            timeout=8,
        )
        if not isinstance(events, list):
            continue
        for ev in events:
            title = ev.get("title") or ""
            if any(k in title.lower() for k in ("exact score", "player props", "total corners")):
                continue
            teams = _split_matchup_title(title)
            if not teams:
                continue
            raw_dt = ev.get("startTime") or ev.get("endDate") or ev.get("startDate")
            ev_date = None
            if raw_dt:
                try:
                    ev_date = dt.datetime.fromisoformat(str(raw_dt).replace("Z", "+00:00")).astimezone(NY_TZ).date()
                except Exception:
                    pass
            g, is_inv = idx.match(sport, teams[0], teams[1], event_date=ev_date)
            if not g:
                continue
            bk = buckets.setdefault(
                (g["board_table"], g["board_game_id"]),
                {"sport": sport, "league": league, "raw_away": teams[0], "raw_home": teams[1], "db_game": g, "is_inv": is_inv, "markets": []},
            )
            bk["markets"].extend(ev.get("markets") or [])

    if not buckets:
        return []

    def _clob_book(tid: str):
        js = _get_json(f"{POLY_CLOB_URL}/book", params={"token_id": tid})
        if not isinstance(js, dict):
            return [], []
        b0 = [(float(b["price"]), float(b["size"]), 1) for b in (js.get("bids") or []) if float(b.get("price") or 0) > 0 and float(b.get("size") or 0) > 0]
        b1 = [(round(1.0 - float(a["price"]), 4), float(a["size"]), 1) for a in (js.get("asks") or []) if 0 < float(a.get("price") or 0) < 1 and float(a.get("size") or 0) > 0]
        return b0, b1

    def _jlist(v) -> List[str]:
        if isinstance(v, list):
            return [str(x) for x in v]
        if isinstance(v, str) and v.strip():
            try:
                return [str(x) for x in json.loads(v)]
            except Exception:
                return []
        return []

    def _proc_bucket(bk: Dict[str, Any]) -> List[Dict[str, Any]]:
        mkts, raw_a, raw_h, g, is_inv = bk["markets"], bk["raw_away"], bk["raw_home"], bk["db_game"], bk["is_inv"]
        res = []
        def _mid_c(m):
            try:
                bb, ba = float(m.get("bestBid") or 0), float(m.get("bestAsk") or 1)
                return 999.0 if (bb <= 0.01 and ba >= 0.99) else abs((bb + ba) / 2.0 - 0.50)
            except Exception:
                return 999.0

        ml = [m for m in mkts if (m.get("sportsMarketType") == "moneyline" or (m.get("sportsMarketType") is None and m.get("groupItemTitle") is None)) and m.get("bestBid") is not None]
        sp = [m for m in mkts if m.get("sportsMarketType") == "spreads" and m.get("bestBid") is not None]
        tot = [m for m in mkts if m.get("sportsMarketType") == "totals" and m.get("bestBid") is not None]

        if ml:
            o0 = _jlist(ml[0].get("outcomes"))
            if len(ml) >= 2 and {x.lower() for x in o0} == {"yes", "no"}:
                am = hm = None
                for m in ml:
                    q = m.get("question") or ""
                    if "draw" in q.lower() or "tie" in q.lower():
                        continue
                    sd = _match_outcome_to_side(q, raw_a, raw_h)
                    if not sd: continue
                    bs = ("home" if sd == "away" else "away") if is_inv else sd
                    if bs == "away": am = m
                    else: hm = m
                if am and hm:
                    ta, th = _jlist(am.get("clobTokenIds")), _jlist(hm.get("clobTokenIds"))
                    if ta and th:
                        ba, na = _clob_book(ta[0])
                        bh, nh = _clob_book(th[0])
                        vna = [p for p, _, _ in na if MIN_VALID_PRICE <= p <= 0.985]
                        vnh = [p for p, _, _ in nh if MIN_VALID_PRICE <= p <= 0.985]
                        met = compute_orderbook_microstructure(
                            ba, bh, market_type="moneyline",
                            volume_usd=float(am.get("volume") or 0) + float(hm.get("volume") or 0),
                            ask_away_override=round(1.0 - max(vna), 4) if vna else None,
                            ask_home_override=round(1.0 - max(vnh), 4) if vnh else None,
                            is_three_way=True,
                        )
                        if met:
                            res.append({"db_game": g, "sport": bk["sport"], "league": bk["league"], "exchange": "polymarket", "market_type": "moneyline", "metrics": met})
            else:
                m0 = ml[0]
                outs, tids = _jlist(m0.get("outcomes")), _jlist(m0.get("clobTokenIds"))
                if len(outs) == 2 and len(tids) >= 2:
                    b0, b1 = _clob_book(tids[0])
                    s0 = _match_outcome_to_side(outs[0], raw_a, raw_h) or "away"
                    bs0 = ("home" if s0 == "away" else "away") if is_inv else s0
                    met = compute_orderbook_microstructure(
                        b0 if bs0 == "away" else b1, b1 if bs0 == "away" else b0,
                        market_type="moneyline", volume_usd=float(m0.get("volume") or 0),
                    )
                    if met:
                        res.append({"db_game": g, "sport": bk["sport"], "league": bk["league"], "exchange": "polymarket", "market_type": "moneyline", "metrics": met})

        if sp:
            m = min(sp, key=_mid_c)
            if _mid_c(m) < 500:
                outs, tids = _jlist(m.get("outcomes")), _jlist(m.get("clobTokenIds"))
                if len(outs) == 2 and len(tids) >= 2:
                    b0, b1 = _clob_book(tids[0])
                    s0 = _match_outcome_to_side(outs[0], raw_a, raw_h) or "away"
                    bs0 = ("home" if s0 == "away" else "away") if is_inv else s0
                    rl = m.get("line")
                    lv = (float(rl) if bs0 == "home" else -float(rl)) if rl is not None else None
                    met = compute_orderbook_microstructure(
                        b0 if bs0 == "away" else b1, b1 if bs0 == "away" else b0,
                        market_type="spread", line=lv, volume_usd=float(m.get("volume") or 0),
                    )
                    if met:
                        res.append({"db_game": g, "sport": bk["sport"], "league": bk["league"], "exchange": "polymarket", "market_type": "spread", "metrics": met})

        if tot:
            m = min(tot, key=_mid_c)
            if _mid_c(m) < 500:
                outs, tids = _jlist(m.get("outcomes")), _jlist(m.get("clobTokenIds"))
                if len(outs) == 2 and len(tids) >= 2:
                    b0, b1 = _clob_book(tids[0])
                    is_o = outs[0].strip().lower().startswith("over")
                    lv = float(m["line"]) if m.get("line") is not None else None
                    met = compute_orderbook_microstructure(
                        b0 if is_o else b1, b1 if is_o else b0,
                        market_type="total", line=lv, volume_usd=float(m.get("volume") or 0),
                    )
                    if met:
                        res.append({"db_game": g, "sport": bk["sport"], "league": bk["league"], "exchange": "polymarket", "market_type": "total", "metrics": met})
        return res

    out = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for chunk in pool.map(_proc_bucket, buckets.values()):
            out.extend(chunk)
    return out


# ==============================================================================
# 6. Exchange Adapter 3: MATCHBOOK (Global Sharp Back/Lay Exchange)
# ==============================================================================

MATCHBOOK_EVENTS_URL = "https://api.matchbook.com/edge/rest/events"
MATCHBOOK_SPORT_IDS = {
    "NFL": 1, "CFB": 2, "MLB": 3, "NBA": 4, "CBB": 5,
    "NHL": 6, "TEN": 9, "SOC": 15, "UFC": 126,
}


def fetch_matchbook_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    """
    Fetches open Matchbook Back/Lay markets + exact per-runner matched USD volume
    for games inside `[now, now + window_minutes]`.
    Note on Matchbook Back/Lay convention:
      - `side == 'lay'`  on runner X = resting BACKER orders wanting to buy X (BID side!)
      - `side == 'back'` on runner X = resting LAYER orders offering to sell X (ASK side!)
      - `decimal_odds` -> implied probability `p = 1.0 / decimal_odds`, contracts = `available_amount * decimal_odds`.
    """
    sids = [str(MATCHBOOK_SPORT_IDS[sp]) for sp in idx.active_sports if sp in MATCHBOOK_SPORT_IDS]
    if not sids:
        return []
    sid_to_sport = {v: k for k, v in MATCHBOOK_SPORT_IDS.items()}

    now_ts = int(dt.datetime.now(UTC_TZ).timestamp())
    end_ts = now_ts + (idx.window_minutes + 15) * 60

    events_all: List[Dict[str, Any]] = []
    for offset in range(0, 400, 100):
        js = _get_json(
            MATCHBOOK_EVENTS_URL,
            params={
                "after": now_ts - 900,
                "before": end_ts,
                "sport-ids": ",".join(sids),
                "states": "open",
                "exchange-type": "back-lay",
                "odds-type": "DECIMAL",
                "include-prices": "true",
                "price-depth": 5,
                "per-page": 100,
                "offset": offset,
            },
            timeout=8,
        )
        if not isinstance(js, dict):
            break
        batch = js.get("events") or []
        events_all.extend(batch)
        total = int(js.get("total") or 0)
        if len(batch) < 100 or (offset + len(batch)) >= total:
            break

    out = []
    for ev in events_all:
        sport = sid_to_sport.get(ev.get("sport-id"))
        if not sport:
            continue
        teams = _split_matchup_title(ev.get("name") or "")
        if not teams:
            continue
        ev_date = None
        if ev.get("start"):
            try:
                ev_date = dt.datetime.fromisoformat(str(ev["start"]).replace("Z", "+00:00")).astimezone(NY_TZ).date()
            except Exception:
                pass
        g, is_inv = idx.match(sport, teams[0], teams[1], event_date=ev_date)
        if not g:
            continue

        def _mb_rungs_and_ask(runner: Dict[str, Any]):
            # Resting buyers of runner = `side == 'lay'` (higher decimal odds = lower prob = BID)
            bids = []
            ask_probs = []
            for pr in runner.get("prices") or []:
                od = float(pr.get("decimal-odds") or pr.get("odds") or 0)
                amt = float(pr.get("available-amount") or 0)
                if od <= 1.01 or amt <= 0:
                    continue
                p = round(1.0 / od, 4)
                if pr.get("side") == "lay":
                    bids.append((p, amt * od, 1))
                elif pr.get("side") == "back":
                    ask_probs.append(p)
            best_ask = min(ask_probs) if ask_probs else None
            return bids, best_ask

        seen_mtypes: Set[str] = set()
        for mkt in ev.get("markets") or []:
            mt_raw = (mkt.get("market-type") or "").lower()
            if mt_raw in ("money_line", "one_x_two") and "moneyline" not in seen_mtypes:
                mtype = "moneyline"
            elif mt_raw == "handicap" and "spread" not in seen_mtypes:
                mtype = "spread"
            elif mt_raw == "total" and "total" not in seen_mtypes:
                mtype = "total"
            else:
                continue

            runners = mkt.get("runners") or []
            ra = rh = None
            line_val = None
            if mtype == "total":
                for rn in runners:
                    rnm = (rn.get("name") or "").strip().lower()
                    if rnm.startswith("over"):
                        ra = rn
                        m_num = re.search(r"(\d+(?:\.\d+)?)", rnm)
                        if m_num: line_val = float(m_num.group(1))
                    elif rnm.startswith("under"):
                        rh = rn
            else:
                for rn in runners:
                    rnm = (rn.get("name") or "").strip()
                    if rnm.lower() in ("draw", "tie"):
                        continue
                    sd = _match_outcome_to_side(rnm, teams[0], teams[1])
                    if not sd:
                        continue
                    bs = ("home" if sd == "away" else "away") if is_inv else sd
                    if bs == "away":
                        ra = rn
                    else:
                        rh = rn
                        if mtype == "spread":
                            m_sp = re.search(r"([+-]?\d+(?:\.\d+)?)\s*$", rnm)
                            if m_sp: line_val = float(m_sp.group(1))

            if not ra or not rh:
                continue
            ba, ask_a = _mb_rungs_and_ask(ra)
            bh, ask_h = _mb_rungs_and_ask(rh)
            vol_a = float(ra.get("volume") or 0.0)
            vol_h = float(rh.get("volume") or 0.0)
            tot_v = vol_a + vol_h
            matched_pct_a = int(round(100.0 * vol_a / tot_v)) if tot_v >= 100.0 else None
            mkt_vol = max(float(mkt.get("volume") or 0.0), tot_v)

            met = compute_orderbook_microstructure(
                ba, bh, market_type=mtype, line=line_val, volume_usd=mkt_vol,
                matched_vol_pct_away=matched_pct_a,
                ask_away_override=ask_a, ask_home_override=ask_h,
                is_three_way=(mt_raw == "one_x_two"),
            )
            if met:
                seen_mtypes.add(mtype)
                out.append({
                    "db_game": g, "sport": sport, "league": sport,
                    "exchange": "matchbook", "market_type": mtype, "metrics": met,
                })
    return out


# ==============================================================================
# 7. Exchange Adapter 4: SMARKETS (UK/EU Back/Lay Exchange)
# ==============================================================================

SMARKETS_BASE_URL = "https://api.smarkets.com/v3"
SMARKETS_DOMAIN_MAP = {
    "NFL": "american_football", "CFB": "american_football",
    "NBA": "basketball", "CBB": "basketball", "WNBA": "basketball",
    "NHL": "ice_hockey", "TEN": "tennis", "SOC": "football",
    "MLB": "baseball", "UFC": "mma",
}


def fetch_smarkets_records(idx: WindowGameIndex) -> List[Dict[str, Any]]:
    domains = sorted({SMARKETS_DOMAIN_MAP[sp] for sp in idx.active_sports if sp in SMARKETS_DOMAIN_MAP})
    if not domains:
        return []

    now_utc = dt.datetime.now(UTC_TZ)
    t_min = (now_utc - dt.timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    t_max = (now_utc + dt.timedelta(minutes=idx.window_minutes + 15)).strftime("%Y-%m-%dT%H:%M:%SZ")

    matched = []
    for dom in domains:
        js = _get_json(
            f"{SMARKETS_BASE_URL}/events/",
            params={
                "state": "upcoming",
                "type_domain": dom,
                "type_scope": "single_event",
                "start_datetime_min": t_min,
                "start_datetime_max": t_max,
                "limit": 100,
            },
            timeout=8,
        )
        if not isinstance(js, dict):
            continue
        for ev in js.get("events") or []:
            teams = _split_matchup_title(ev.get("name") or "")
            if not teams:
                continue
            ev_date = None
            if ev.get("start_datetime"):
                try:
                    ev_date = dt.datetime.fromisoformat(str(ev["start_datetime"]).replace("Z", "+00:00")).astimezone(NY_TZ).date()
                except Exception:
                    pass
            # Try all active sports mapped to this Smarkets domain
            for sp in [s for s, d in SMARKETS_DOMAIN_MAP.items() if d == dom and s in idx.active_sports]:
                g, is_inv = idx.match(sp, teams[0], teams[1], event_date=ev_date)
                if g:
                    matched.append((ev["id"], sp, teams[0], teams[1], g, is_inv))
                    break

    if not matched:
        return []

    def _proc_sm(item):
        eid, sp, raw_a, raw_h, g, is_inv = item
        mkts = (_get_json(f"{SMARKETS_BASE_URL}/events/{eid}/markets/") or {}).get("markets") or []
        out = []
        chosen_ml = next((m for m in mkts if (m.get("market_type") or {}).get("name") in ("WINNER_2_WAY", "WINNER_3_WAY")), None)
        if not chosen_ml:
            return out
        mid = chosen_ml["id"]
        cts = (_get_json(f"{SMARKETS_BASE_URL}/markets/{mid}/contracts/") or {}).get("contracts") or []
        qs = _get_json(f"{SMARKETS_BASE_URL}/markets/{mid}/quotes/") or {}
        vols = (_get_json(f"{SMARKETS_BASE_URL}/markets/{mid}/volumes/") or {}).get("volumes") or []
        vol_usd = float(vols[0].get("volume") or 0) * GBP_TO_USD_APPROX if vols else 0.0

        cid_a = cid_h = None
        for c in cts:
            nm = (c.get("name") or "").strip()
            if nm.lower() in ("draw", "tie"):
                continue
            sd = _match_outcome_to_side(nm, raw_a, raw_h)
            if not sd: continue
            bs = ("home" if sd == "away" else "away") if is_inv else sd
            if bs == "away": cid_a = str(c["id"])
            else: cid_h = str(c["id"])
        if not cid_a or not cid_h:
            return out

        def _sm_rungs(cid: str):
            qobj = qs.get(cid) or {}
            bids = [
                (round(float(b["price"]) / 10000.0, 4), float(b["quantity"]) * GBP_TO_USD_APPROX / 10000.0, 1)
                for b in (qobj.get("bids") or []) if float(b.get("price") or 0) > 0 and float(b.get("quantity") or 0) > 0
            ]
            offers = [round(float(o["price"]) / 10000.0, 4) for o in (qobj.get("offers") or []) if float(o.get("price") or 0) > 0]
            return bids, (min(offers) if offers else None)

        ba, ask_a = _sm_rungs(cid_a)
        bh, ask_h = _sm_rungs(cid_h)
        is_3w = (chosen_ml.get("market_type") or {}).get("name") == "WINNER_3_WAY"
        met = compute_orderbook_microstructure(
            ba, bh, market_type="moneyline", volume_usd=vol_usd,
            ask_away_override=ask_a, ask_home_override=ask_h, is_three_way=is_3w,
        )
        if met:
            out.append({"db_game": g, "sport": sp, "league": sp, "exchange": "smarkets", "market_type": "moneyline", "metrics": met})
        return out

    all_out = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for chunk in pool.map(_proc_sm, matched):
            all_out.extend(chunk)
    return all_out


# ==============================================================================
# 8. Exchange Adapter 5: NOVIG (US P2P Sports Exchange)
# ==============================================================================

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
        if after_c:
            params["after"] = after_c
        js = _get_json(f"{NOVIG_BASE_URL}/events", params=params, timeout=8)
        if not js:
            break
        items = js.get("items") or []
        for ev in items:
            sp = NOVIG_LEAGUE_MAP.get(ev.get("league") or "")
            if not sp or sp not in idx.active_sports:
                continue
            st = (ev.get("status") or "").upper()
            if any(w in st for w in ("CLOSED", "SETTLED", "CANCELED", "FINAL")):
                continue
            sts = ev.get("startsTs")
            if sts and (sts < min_ts_ms or sts > max_ts_ms):
                continue
            teams = _split_matchup_title(ev.get("description") or "")
            if not teams:
                continue
            ev_date = dt.datetime.fromtimestamp(sts / 1000.0, tz=UTC_TZ).astimezone(NY_TZ).date() if sts else None
            g, is_inv = idx.match(sp, teams[0], teams[1], event_date=ev_date)
            if g:
                matched[ev["eventId"]] = {
                    "eventId": ev["eventId"], "sport": sp, "league": ev.get("league") or sp,
                    "raw_away": teams[0], "raw_home": teams[1], "db_game": g, "is_inv": is_inv, "markets": [],
                }
        after_c = js.get("next")
        if not after_c or len(items) < 500:
            break

    if not matched:
        return []

    eids = list(matched.keys())
    for i in range(0, len(eids), 25):
        chunk = eids[i : i + 25]
        mjs = _get_json(
            f"{NOVIG_BASE_URL}/markets",
            params={"event": ",".join(chunk), "marketType": "MONEY,SPREAD,TOTAL,MONEYLINE_3_WAY_WIN", "limit": 500},
            timeout=10,
        )
        for m in (mjs or {}).get("items") or []:
            eid = m.get("eventId")
            if eid in matched:
                matched[eid]["markets"].append(m)

    def _ladder(orders_by_oid: Dict[str, Any], o_obj: Dict[str, Any]):
        by_p: Dict[float, List[float]] = {}
        for od in orders_by_oid.get(o_obj.get("outcomeId") or "") or []:
            try:
                p, q = round(float(od.get("price") or 0), 4), float(od.get("qty") or 0) / 100.0
                if p > 0 and q > 0:
                    by_p.setdefault(p, [0.0, 0])
                    by_p[p][0] += q
                    by_p[p][1] += 1
            except Exception:
                continue
        if by_p:
            return [(p, v[0], int(v[1])) for p, v in by_p.items()]
        tb = o_obj.get("bid") or {}
        try:
            p, q = round(float(tb.get("price") or 0), 4), float(tb.get("qty") or 0) / 100.0
            return [(p, q, 1)] if (p > 0 and q > 0) else []
        except Exception:
            return []

    def _proc_nv(ev: Dict[str, Any]) -> List[Dict[str, Any]]:
        mkts, raw_a, raw_h, g, is_inv = ev["markets"], ev["raw_away"], ev["raw_home"], ev["db_game"], ev["is_inv"]
        out = []
        def _score(m):
            outs = m.get("outcomes") or []
            if len(outs) != 2: return -999.0
            b0 = float((outs[0].get("bid") or {}).get("price") or 0)
            b1 = float((outs[1].get("bid") or {}).get("price") or 0)
            return -999.0 if (b0 < MIN_VALID_PRICE or b1 < MIN_VALID_PRICE or b0 + b1 < 0.50) else (b0 + b1) - 0.85 * abs(b0 - b1)

        for mt_key, mtype in (("MONEY", "moneyline"), ("SPREAD", "spread"), ("TOTAL", "total")):
            pool_m = [m for m in mkts if m.get("marketType") == mt_key and m.get("status") == "OPEN"]
            if not pool_m:
                continue
            bm = max(pool_m, key=_score)
            if _score(bm) < -100:
                continue
            outs = bm.get("outcomes") or []
            bjs = _get_json(f"{NOVIG_BASE_URL}/markets/{bm['marketId']}/book", timeout=3.5, retries=1) or {}
            ob = bjs.get("orders") or {}
            oa = oh = None
            lv = None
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
            if not oa or not oh:
                continue
            vol_nv = float(bm.get("volume") or 0) / 100.0
            met = compute_orderbook_microstructure(_ladder(ob, oa), _ladder(ob, oh), market_type=mtype, line=lv, volume_usd=vol_nv)
            if met:
                out.append({"db_game": g, "sport": ev["sport"], "league": ev["league"], "exchange": "novig", "market_type": mtype, "metrics": met})
        return out

    all_out = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for chunk in pool.map(_proc_nv, [e for e in matched.values() if e["markets"]]):
            all_out.extend(chunk)
    return all_out


# ==============================================================================
# 9. Persistence (High-Volume Gate >= $100k) + Cross-Exchange Diff Rollup
# ==============================================================================

EX_CODE = {"kalshi": "kl", "polymarket": "pm", "matchbook": "mb", "smarkets": "sm", "novig": "nv", "prophetx": "px"}
US_EXCHANGES = {"kalshi", "novig", "prophetx"}
GLOBAL_EXCHANGES = {"polymarket", "matchbook", "smarkets"}


def _weighted_avg(pairs: List[Tuple[float, float]]) -> Optional[float]:
    if not pairs:
        return None
    w_sum = sum(w for _, w in pairs)
    if w_sum <= 0:
        return None
    return sum(v * w for v, w in pairs) / w_sum


def persist_high_volume_snapshots_and_rollup(
    conn,
    records: List[Dict[str, Any]],
    min_cash_usd: float = 100000.0,
    dry_run: bool = False,
) -> Tuple[int, int, int]:
    """
    Groups records by `(board_table, board_game_id, market_type)`.
    Filters strictly to game-markets where `total_exchange_cash_usd >= min_cash_usd`.
    Appends time-series rows to `research.exchange_pregame_snapshots` (respecting 9m dedup)
    and rolls up T-0 closing signals, 2h->T0 velocity deltas, and cross-exchange diffs
    into `research.exchange_pregame_summary`.
    """
    grouped: Dict[Tuple[str, int, str], List[Dict[str, Any]]] = {}
    for rec in records:
        g = rec["db_game"]
        key = (g["board_table"], int(g["board_game_id"]), rec["market_type"])
        grouped.setdefault(key, []).append(rec)

    qualifying_keys = []
    skipped_low_vol = 0
    for key, recs in grouped.items():
        tot_cash = sum(float(r["metrics"]["cash_total_usd"]) for r in recs)
        if tot_cash >= min_cash_usd:
            qualifying_keys.append((key, recs, tot_cash))
        else:
            skipped_low_vol += 1

    if not qualifying_keys:
        return 0, 0, skipped_low_vol

    appended_snaps = 0
    rolled_up = 0

    with conn.cursor() as cur:
        for (b_table, b_id, mtype), recs, _tot_cash in qualifying_keys:
            if dry_run:
                appended_snaps += len(recs)
                rolled_up += 1
                continue

            for rec in recs:
                g = rec["db_game"]
                m = rec["metrics"]
                # Dedup: skip if we already logged a snapshot for this game+exchange+market within SNAPSHOT_MIN_GAP_SEC
                cur.execute(
                    """
                    SELECT EXTRACT(EPOCH FROM (NOW() - captured_at))
                    FROM research.exchange_pregame_snapshots
                    WHERE board_table = %s AND board_game_id = %s AND exchange = %s AND market_type = %s
                    ORDER BY captured_at DESC
                    LIMIT 1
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
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s,
                        %s, %s,
                        %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s,
                        %s, %s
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
                appended_snaps += 1

            # Recompute full 2h -> T-0 summary & cross-exchange diffs from all recorded snapshots for this game+market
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
            hist = cur.fetchall()
            if not hist:
                continue

            first_row = hist[0]
            game_id, tennis_gid, sport, game_date, away_team, home_team = first_row[:6]

            by_ex: Dict[str, List[Any]] = {}
            for row in hist:
                by_ex.setdefault(row[6], []).append(row)

            first_mins = max(int(r[8]) for r in hist)
            last_mins = min(int(r[8]) for r in hist)

            cols: Dict[str, Any] = {
                "exchange_count": len(by_ex),
                "snapshot_count": len(hist),
                "first_mins_to_kickoff": first_mins,
                "last_mins_to_kickoff": last_mins,
            }

            latest_by_ex: Dict[str, Any] = {}
            first_by_ex: Dict[str, Any] = {}
            tot_ex_cash = 0.0
            max_ex_cash = 0.0
            chosen_line = None

            cons_cash_pairs, cons_diff_pairs, cons_prob_pairs = [], [], []
            first_cash_pairs, first_prob_pairs = [], []
            us_cash_pairs, us_prob_pairs = [], []
            glob_cash_pairs, glob_prob_pairs = [], []
            ex_cash_vals: List[int] = []

            for ex_name, rows in by_ex.items():
                f_r, l_r = rows[0], rows[-1]
                first_by_ex[ex_name] = f_r
                latest_by_ex[ex_name] = l_r
                code = EX_CODE.get(ex_name)
                if not code:
                    continue

                line_v = l_r[9]
                if chosen_line is None and line_v is not None:
                    chosen_line = line_v
                prob_l = float(l_r[10]) if l_r[10] is not None else None
                prob_f = float(f_r[10]) if f_r[10] is not None else None
                sp_l = float(l_r[11]) if l_r[11] is not None else None
                cash_usd = float(l_r[12] or 0.0)
                matched_pct = l_r[13]
                cash_l = int(l_r[14]) if l_r[14] is not None else None
                cash_f = int(f_r[14]) if f_r[14] is not None else None
                diff_l = int(l_r[15]) if l_r[15] is not None else None

                tot_ex_cash += cash_usd
                max_ex_cash = max(max_ex_cash, cash_usd)
                w = math.log1p(max(100.0, cash_usd))

                cols[f"cash_{code}"] = cash_l
                cols[f"prob_{code}"] = round(prob_l, 4) if prob_l is not None else None
                cols[f"cash_usd_{code}"] = round(cash_usd, 2)
                if code in ("kl", "pm", "nv"):
                    cols[f"diff_{code}"] = diff_l
                if code == "mb":
                    cols["matched_pct_mb"] = matched_pct
                if code != "px":
                    cols[f"spread_{code}"] = round(sp_l, 2) if sp_l is not None else None
                    cols[f"delta_cash_{code}_2h"] = (cash_l - cash_f) if (cash_l is not None and cash_f is not None and len(rows) >= 2) else None

                if cash_l is not None:
                    cons_cash_pairs.append((float(cash_l), w))
                    ex_cash_vals.append(cash_l)
                    if ex_name in US_EXCHANGES:
                        us_cash_pairs.append((float(cash_l), w))
                    elif ex_name in GLOBAL_EXCHANGES:
                        glob_cash_pairs.append((float(cash_l), w))
                if cash_f is not None:
                    first_cash_pairs.append((float(cash_f), w))
                if diff_l is not None:
                    cons_diff_pairs.append((float(diff_l), w))
                if prob_l is not None:
                    cons_prob_pairs.append((prob_l, w))
                    if ex_name in US_EXCHANGES:
                        us_prob_pairs.append((prob_l, w))
                    elif ex_name in GLOBAL_EXCHANGES:
                        glob_prob_pairs.append((prob_l, w))
                if prob_f is not None:
                    first_prob_pairs.append((prob_f, w))

            cols["line"] = chosen_line
            cols["total_exchange_cash_usd"] = round(tot_ex_cash, 2)
            cols["max_single_exchange_cash_usd"] = round(max_ex_cash, 2)

            c_cash = int(round(_weighted_avg(cons_cash_pairs))) if cons_cash_pairs else None
            c_diff = int(round(_weighted_avg(cons_diff_pairs))) if cons_diff_pairs else None
            c_prob = round(_weighted_avg(cons_prob_pairs), 4) if cons_prob_pairs else None
            f_cash = int(round(_weighted_avg(first_cash_pairs))) if first_cash_pairs else None
            f_prob = round(_weighted_avg(first_prob_pairs), 4) if first_prob_pairs else None

            cols["consensus_cash_away"] = c_cash
            cols["consensus_diff_away"] = c_diff
            cols["consensus_prob_away"] = c_prob
            cols["first_consensus_cash_away"] = f_cash
            cols["first_consensus_prob_away"] = f_prob

            has_trajectory = (first_mins - last_mins) >= 10
            cols["delta_cash_2h_to_t0"] = (c_cash - f_cash) if (has_trajectory and c_cash is not None and f_cash is not None) else None
            cols["delta_prob_2h_to_t0_cents"] = round((c_prob - f_prob) * 100.0, 2) if (has_trajectory and c_prob is not None and f_prob is not None) else None

            if c_cash is None or (abs(c_cash - 50) < 3 and abs(c_diff or 0) < 4):
                b_side = "NEUTRAL"
            elif mtype == "total":
                b_side = "OVER" if (c_cash - 50 + 0.3 * (c_diff or 0)) >= 0 else "UNDER"
            else:
                b_side = "AWAY" if (c_cash - 50 + 0.3 * (c_diff or 0)) >= 0 else "HOME"
            cols["consensus_bigger_side"] = b_side

            # Cross-exchange pairwise & US-vs-Global diffs
            kl_c, pm_c, mb_c, nv_c = cols.get("cash_kl"), cols.get("cash_pm"), cols.get("cash_mb"), cols.get("cash_nv")
            kl_p, pm_p = cols.get("prob_kl"), cols.get("prob_pm")
            cols["diff_kl_minus_pm_cash"] = (kl_c - pm_c) if (kl_c is not None and pm_c is not None) else None
            cols["diff_kl_minus_pm_prob_cents"] = round((kl_p - pm_p) * 100.0, 2) if (kl_p is not None and pm_p is not None) else None
            cols["diff_kl_minus_mb_cash"] = (kl_c - mb_c) if (kl_c is not None and mb_c is not None) else None
            cols["diff_pm_minus_mb_cash"] = (pm_c - mb_c) if (pm_c is not None and mb_c is not None) else None
            cols["diff_kl_minus_nv_cash"] = (kl_c - nv_c) if (kl_c is not None and nv_c is not None) else None

            us_c = int(round(_weighted_avg(us_cash_pairs))) if us_cash_pairs else None
            gl_c = int(round(_weighted_avg(glob_cash_pairs))) if glob_cash_pairs else None
            us_p = _weighted_avg(us_prob_pairs)
            gl_p = _weighted_avg(glob_prob_pairs)
            cols["us_cash_away"] = us_c
            cols["global_cash_away"] = gl_c
            cols["diff_global_minus_us_cash"] = (gl_c - us_c) if (gl_c is not None and us_c is not None) else None
            cols["diff_global_minus_us_prob_cents"] = round((gl_p - us_p) * 100.0, 2) if (gl_p is not None and us_p is not None) else None
            cols["max_exchange_cash_spread"] = (max(ex_cash_vals) - min(ex_cash_vals)) if len(ex_cash_vals) >= 2 else 0
            cols["all_exchanges_agree"] = bool(
                len(ex_cash_vals) >= 2 and (all(v >= 54 for v in ex_cash_vals) or all(v <= 46 for v in ex_cash_vals))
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
            rolled_up += 1

    return appended_snaps, rolled_up, skipped_low_vol


# ==============================================================================
# 10. Built-In Predictive Value & Cross-Exchange Diff Grader (`--grade`)
# ==============================================================================

def run_grader(conn, min_cash_usd: float = 100000.0) -> None:
    """
    Evaluates standalone exchange cash %, 2h->T0 late steam velocity, and cross-exchange
    diffs against completed `sports.data` final scores.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.sport, s.market_type, s.line, s.total_exchange_cash_usd,
                   s.first_mins_to_kickoff, s.last_mins_to_kickoff,
                   s.cash_kl, s.cash_pm, s.cash_mb, s.cash_sm, s.cash_nv,
                   s.consensus_cash_away, s.consensus_prob_away, s.consensus_bigger_side,
                   s.delta_cash_2h_to_t0, s.delta_prob_2h_to_t0_cents,
                   s.diff_kl_minus_pm_cash, s.diff_global_minus_us_cash,
                   s.diff_global_minus_us_prob_cents, s.all_exchanges_agree,
                   d.away_score, d.home_score, d.line_spread_dk, d.line_total_dk,
                   d.cash_dk, d.tickets_dk, d.cash_circa
            FROM research.exchange_pregame_summary s
            JOIN sports.data d ON d.id = s.game_id
            WHERE d.is_final IS TRUE
              AND d.away_score IS NOT NULL AND d.home_score IS NOT NULL
              AND s.total_exchange_cash_usd >= %s
            """,
            (min_cash_usd,),
        )
        rows = cur.fetchall()

    print(f"\n📊 [Exchange Research Grader] Graded High-Volume (>={min_cash_usd:,.0f}) Final Markets: {len(rows)}")
    if not rows:
        print("  No finalized high-volume markets recorded in research.exchange_pregame_summary yet.")
        return

    def _outcome(mtype: str, away_pick: bool, a_sc: float, h_sc: float, line_ex, sp_dk, tot_dk) -> Optional[bool]:
        if mtype == "moneyline":
            if a_sc == h_sc: return None
            return (a_sc > h_sc) if away_pick else (h_sc > a_sc)
        if mtype == "spread":
            ln = line_ex if line_ex is not None else sp_dk
            if ln is None: return None
            margin = h_sc + float(ln) - a_sc
            if margin == 0: return None
            return (margin < 0) if away_pick else (margin > 0)
        if mtype == "total":
            ln = line_ex if line_ex is not None else tot_dk
            if ln is None: return None
            tot = a_sc + h_sc
            if tot == float(ln): return None
            return (tot > float(ln)) if away_pick else (tot < float(ln))
        return None

    tests = [
        ("Standalone: Kalshi Cash >= 56%",          lambda r: None if r[6] is None or abs(r[6] - 50) < 6 else (r[6] > 50)),
        ("Standalone: Polymarket Cash >= 56%",      lambda r: None if r[7] is None or abs(r[7] - 50) < 6 else (r[7] > 50)),
        ("Standalone: Matchbook Cash >= 56%",       lambda r: None if r[8] is None or abs(r[8] - 50) < 6 else (r[8] > 50)),
        ("Standalone: Smarkets Cash >= 56%",        lambda r: None if r[9] is None or abs(r[9] - 50) < 6 else (r[9] > 50)),
        ("Standalone: Novig Cash >= 56%",           lambda r: None if r[10] is None or abs(r[10] - 50) < 6 else (r[10] > 50)),
        ("Standalone: Consensus Cash >= 56%",       lambda r: None if r[11] is None or abs(r[11] - 50) < 6 else (r[11] > 50)),
        ("Agreement: All Exchanges Agree (>=54%)",  lambda r: None if not r[19] or r[11] is None else (r[11] > 50)),
        ("2h->T0 Steam: Cash Velocity |dCash|>=8%", lambda r: None if r[14] is None or abs(r[14]) < 8 else (r[14] > 0)),
        ("2h->T0 Steam: Prob Velocity |dProb|>=2c", lambda r: None if r[15] is None or abs(float(r[15])) < 2.0 else (float(r[15]) > 0)),
        ("Diff: Follow Global vs US (|diff|>=15%)", lambda r: None if r[17] is None or abs(r[17]) < 15 else (r[17] > 0)),
        ("Diff: Follow Global Prob Edge (>=1.5c)",  lambda r: None if r[18] is None or abs(float(r[18])) < 1.5 else (float(r[18]) > 0)),
        ("Diff: Follow Kalshi vs Poly (|diff|>=15%)", lambda r: None if r[16] is None or abs(r[16]) < 15 else (r[16] > 0)),
        ("Diff: Exchange Consensus vs DK Public",   lambda r: None if r[11] is None or r[24] is None or abs(r[11] - int(r[24])) < 15 else (r[11] > int(r[24]))),
    ]

    for label, fn in tests:
        by_m: Dict[str, List[int]] = {"moneyline": [0, 0], "spread": [0, 0], "total": [0, 0]}
        for r in rows:
            pick_a = fn(r)
            if pick_a is None:
                continue
            won = _outcome(r[1], pick_a, float(r[20]), float(r[21]), r[2], r[22], r[23])
            if won is None:
                continue
            by_m[r[1]][1] += 1
            if won:
                by_m[r[1]][0] += 1
        tot_w = sum(v[0] for v in by_m.values())
        tot_n = sum(v[1] for v in by_m.values())
        if tot_n == 0:
            continue
        ml_s = f"{by_m['moneyline'][0]}-{by_m['moneyline'][1]-by_m['moneyline'][0]}"
        sp_s = f"{by_m['spread'][0]}-{by_m['spread'][1]-by_m['spread'][0]}"
        to_s = f"{by_m['total'][0]}-{by_m['total'][1]-by_m['total'][0]}"
        print(f"  {label:43s} | ALL: {tot_w:3d}/{tot_n:3d} ({100.0*tot_w/tot_n:5.1f}%) | ML {ml_s:7s} | SP {sp_s:7s} | TOT {to_s:7s}")


# ==============================================================================
# 11. CLI Entrypoint
# ==============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(
        description="High-volume (>=$100k) 2h->T0 multi-exchange orderbook tracker & cross-exchange diff research tool (non-replicated research schema)."
    )
    parser.add_argument("--window-minutes", type=int, default=125, help="Minutes ahead of kickoff to poll (default: 125 = 2h -> T-0)")
    parser.add_argument("--min-cash-usd", type=float, default=100000.0, help="Minimum combined exchange cash/volume USD to record (default: 100000)")
    parser.add_argument("--sport", type=str, default=None, help="Optional comma-separated sport filter (e.g. NFL,NBA,NHL,CBB,TEN,SOC)")
    parser.add_argument("--exchange", type=str, default="all", help="Comma-separated exchanges: kalshi,polymarket,matchbook,smarkets,novig (default: all)")
    parser.add_argument("--grade", action="store_true", help="Grade finalized high-volume markets in research.exchange_pregame_summary and exit")
    parser.add_argument("--dry-run", action="store_true", help="Run without writing to PostgreSQL")
    args = parser.parse_args()

    conn = get_db_connection()
    if not args.dry_run:
        ensure_research_tables(conn)

    if args.grade:
        run_grader(conn, min_cash_usd=args.min_cash_usd)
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
        print(f"⏭️ [Exchange Research] 0 pre-game board matches starting within next {args.window_minutes}m. Exiting cleanly (0 API calls).")
        cur.close()
        conn.close()
        return

    print(
        f"📡 [Exchange Research] {len(idx.games)} pre-game matches in next {args.window_minutes}m "
        f"(sports={','.join(sorted(idx.active_sports))}, min_cash=${args.min_cash_usd:,.0f})..."
    )

    all_records: List[Dict[str, Any]] = []
    adapters = [
        ("kalshi", fetch_kalshi_records),
        ("polymarket", fetch_polymarket_records),
        ("matchbook", fetch_matchbook_records),
        ("smarkets", fetch_smarkets_records),
        ("novig", fetch_novig_records),
    ]

    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = {pool.submit(fn, idx): name for name, fn in adapters if name in req_ex}
        for fut in as_completed(futs):
            name = futs[fut]
            try:
                recs = fut.result()
                print(f"  ✅ [{name.upper():10s}] Matched {len(recs)} orderbook markets in window.")
                all_records.extend(recs)
            except Exception as exc:
                print(f"  ⚠️ [{name.upper():10s}] Adapter error: {exc}")

    snaps, summaries, skipped = persist_high_volume_snapshots_and_rollup(
        conn, all_records, min_cash_usd=args.min_cash_usd, dry_run=args.dry_run
    )
    print(
        f"💾 [Exchange Research] Appended {snaps} snapshot(s) across {summaries} high-volume (>={args.min_cash_usd:,.0f}) "
        f"game-market(s) (filtered out {skipped} below threshold)."
    )

    # Preview qualifying high-volume markets and cross-exchange diffs
    by_gm: Dict[Tuple[str, int, str], List[Dict[str, Any]]] = {}
    for rec in all_records:
        g = rec["db_game"]
        by_gm.setdefault((g["board_table"], g["board_game_id"], rec["market_type"]), []).append(rec)

    qual = [
        (sum(float(r["metrics"]["cash_total_usd"]) for r in recs), recs)
        for recs in by_gm.values()
        if sum(float(r["metrics"]["cash_total_usd"]) for r in recs) >= args.min_cash_usd
    ]
    qual.sort(key=lambda x: x[0], reverse=True)
    if qual:
        print("\n" + "=" * 112)
        print(f"🔥 HIGH-VOLUME (>={args.min_cash_usd:,.0f}) PRE-GAME EXCHANGE SIGNALS & CROSS-EXCHANGE DIFFS")
        print("=" * 112)
        for tot_c, recs in qual[:20]:
            g = recs[0]["db_game"]
            mtype = recs[0]["market_type"].upper()
            parts = []
            for r in sorted(recs, key=lambda x: x["exchange"]):
                m = r["metrics"]
                ex_tag = EX_CODE.get(r["exchange"], r["exchange"][:2]).upper()
                parts.append(f"{ex_tag}:{m['cash_pct_away']}%({m['mid_prob_away']*100:.0f}c,${m['cash_total_usd']/1000:.0f}k)")
            print(
                f"  T-{g['mins_to_kickoff']:3d}m | #{g['board_game_id']} [{g['sport']:3s}] {g['away_team']} @ {g['home_team']} | "
                f"{mtype:9s} | Cash=${tot_c:,.0f} | {' | '.join(parts)}"
            )
        print("=" * 112)

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
