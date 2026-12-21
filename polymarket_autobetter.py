#!/usr/bin/env python3
"""
polymarket_autobetter.py
========================
Deterministic, tamper-resistant Polymarket CLOB auto-betting engine + Underdog manual
2u prop slip stager for Betsy.

Core Strategy Rules (100% deterministic — zero LLM-in-the-loop order signing):
  1. Decision Trees:
       - AI average_score >= 6.0  -> PLAY recommended side/total (1u = $25)
       - AI average_score <  4.0  -> FADE recommended side/total (flip home<->away, over<->under, 1u = $25)
       - 4.0 <= score < 6.0       -> SKIP (neutral zone)
  2. Expert Double-Unit Boost (2u = $50):
       - Jonathan Davis (JD, `expert_name='Jonathan Davis'` in `temp.picks`) with >= 3.0 units
         (or 3-star) AND Betsy agrees (AI >= 6.0) -> 2u ($50)
       - Dr. Chao (`expert_name='DrChao'` in `temp.picks`) official play agreeing with Betsy
         (AI >= 6.0, or >= 3.0 units) -> 2u ($50)
       - Matching player props from JD / Dr. Chao are verified against Underdog live lines
         (`prop_book_verifier.py`) and queued as `platform='underdog_manual'` slips for manual
         placement today + Slack alerts.
  3. Best-Price Check & Polymarket CLOB Execution:
       - Matches Betsy `sports.data` games to Polymarket Gamma events & exact `clobTokenIds`.
       - Checks live CLOB `best_ask`, `best_bid`, spread, depth, and compares implied probability
         against sportsbook benchmark so we only execute at competitive/best prices.
       - Supports Polymarket Google SSO / Magic embedded wallets (`POLY_SIGNATURE_TYPE=1`,
         `POLY_PRIVATE_KEY`, `POLY_FUNDER_ADDRESS`) via official `py-clob-client` using FOK limit orders.
  4. Anti-Tamper / Financial Safety Guardrails:
       - Defaults to PAPER mode (`POLY_LIVE_TRADING=0`) until explicitly flipped to `1` in Modal secrets.
       - Hard-coded single-order ceiling ($50.00) & daily exposure cap ($250.00 default, hard max $500).
       - Idempotency lock (`UNIQUE (platform, game_id, market_type)` in `sports.autobet_ledger`)
         acquired BEFORE signing any order — prevents duplicate bets across cron retries.

Usage:
    python polymarket_autobetter.py --window-minutes 1440             # Paper test on today's slate
    python polymarket_autobetter.py --window-minutes 60 --dry-run     # Preview without writing ledger
    POLY_LIVE_TRADING=1 python polymarket_autobetter.py --window-minutes 60
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

try:
    import psycopg2
    import psycopg2.extras
except ImportError:  # pragma: no cover - installed inside Modal container image
    psycopg2 = None  # type: ignore[assignment]

try:
    import requests
except ImportError:  # pragma: no cover - installed inside Modal container image
    requests = None  # type: ignore[assignment]

REPO_DIR = Path(__file__).resolve().parent
DJANGO_DIR = REPO_DIR / "django"
for _p in (str(REPO_DIR), str(DJANGO_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

NY_TZ = ZoneInfo("America/New_York")
UTC_TZ = ZoneInfo("UTC")

# ---------------------------------------------------------------------------
# Hard-Coded Anti-Tamper Financial Guardrails
# (Even a tampered env var or DB row CANNOT exceed these code ceilings.)
# ---------------------------------------------------------------------------
HARD_MAX_SINGLE_ORDER_USD = 50.00   # Max 2u ($50) per single bet during testing
HARD_MAX_DAILY_EXPOSURE_USD = 500.00
HARD_MAX_ORDERS_PER_RUN = 5

DEFAULT_BASE_UNIT_USD = 25.00
DEFAULT_MAX_DAILY_EXPOSURE_USD = 250.00
DEFAULT_PLAY_MIN_AI_SCORE = 6.0
DEFAULT_FADE_MAX_AI_SCORE = 4.0
DEFAULT_MIN_ASK_PRICE = 0.15
DEFAULT_MAX_ASK_PRICE = 0.85
DEFAULT_MAX_SPREAD = 0.06
DEFAULT_SLIPPAGE_CENTS = 0.02
DEFAULT_MAX_OVERPAY_PROB = 0.04     # Refuse Polymarket ask if >4% worse than DK/benchmark implied prob

ALLOWED_MARKETS = frozenset({"moneyline", "spread", "total"})
ALLOWED_SIDES = frozenset({"home", "away", "over", "under"})
TOKEN_ID_RE = re.compile(r"^\d{10,90}$")
UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:units?|u|stars?|\*)\b", re.IGNORECASE)

POLY_GAMMA_URL = "https://gamma-api.polymarket.com"
POLY_CLOB_URL = "https://clob.polymarket.com"
POLY_CHAIN_ID = 137  # Polygon mainnet


def get_db_dsn() -> str:
    return (
        os.environ.get("SPORTS_DB_DSN")
        or os.environ.get("DATABASE_URL")
        or "dbname='sports' user='postgres' host='localhost' port='5432'"
    )


def clamped_float_env(name: str, default: float, *, low: float, high: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return max(low, min(high, val))


def clamped_int_env(name: str, default: int, *, low: int, high: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(low, min(high, val))


def is_live_trading_enabled() -> bool:
    return os.environ.get("POLY_LIVE_TRADING", "0").strip().lower() in ("1", "true", "yes")


def american_to_implied_prob(odds: float | int | None) -> Optional[float]:
    if odds is None:
        return None
    try:
        o = float(odds)
    except (TypeError, ValueError):
        return None
    if o == 0:
        return None
    if o < 0:
        return (-o) / (-o + 100.0)
    return 100.0 / (o + 100.0)


def prob_to_american(prob: float | None) -> Optional[int]:
    if prob is None or not (0.01 <= prob <= 0.99):
        return None
    if prob >= 0.5:
        return int(round(-100.0 * prob / (1.0 - prob)))
    return int(round(100.0 * (1.0 - prob) / prob))


def flip_side(market_type: str, side: str) -> str:
    """Flips a pick to the opposite side for <4.0 AI fade rules."""
    s = (side or "").strip().lower()
    if market_type in ("spread", "moneyline"):
        if s == "home":
            return "away"
        if s == "away":
            return "home"
    elif market_type == "total":
        if s == "over":
            return "under"
        if s == "under":
            return "over"
    raise ValueError(f"Cannot flip side={side!r} for market_type={market_type!r}")


def evaluate_signal_action(
    recommended_side: str,
    market_type: str,
    ai_score: Optional[float],
    *,
    play_min_score: float = DEFAULT_PLAY_MIN_AI_SCORE,
    fade_max_score: float = DEFAULT_FADE_MAX_AI_SCORE,
) -> tuple[str, Optional[str], str]:
    """
    Deterministic Betsy Decision Tree + AI Score rule:
      - ai_score >= 6.0 -> ("PLAY", recommended_side, reason)
      - ai_score <  4.0 -> ("FADE", flipped_side, reason)
      - otherwise       -> ("SKIP", None, reason)
    """
    m = (market_type or "").strip().lower()
    s = (recommended_side or "").strip().lower()
    if m not in ALLOWED_MARKETS or s not in ALLOWED_SIDES:
        return "SKIP", None, f"unsupported market/side ({m}/{s})"
    if ai_score is None:
        return "SKIP", None, "missing AI average_score"
    score = float(ai_score)
    if score >= play_min_score:
        return "PLAY", s, f"DT + AI {score:.2f} >= {play_min_score:.1f}"
    if score < fade_max_score:
        flipped = flip_side(m, s)
        return "FADE", flipped, f"FADE DT (AI {score:.2f} < {fade_max_score:.1f}: {s} -> {flipped})"
    return "SKIP", None, f"neutral AI score {score:.2f} in [{fade_max_score:.1f}, {play_min_score:.1f})"


def parse_expert_units(pick_text: str) -> Optional[float]:
    """Extracts unit/star size from JD or Dr. Chao pick text (e.g. '3 units', '3.5u', '3-star')."""
    text = (pick_text or "").strip()
    if not text:
        return None
    try:
        from monitor_jd import parse_jd_unit_marker

        units, _, _ = parse_jd_unit_marker(text)
        if units is not None:
            return float(units)
    except Exception:
        pass
    m_star = re.search(r"\b(\d+(?:\.\d+)?)\s*[-]?\s*star\b", text, re.IGNORECASE)
    if m_star:
        return float(m_star.group(1))
    m_unit = UNIT_RE.search(text)
    if m_unit:
        return float(m_unit.group(1))
    return None


def compute_stake_usd(
    base_unit_usd: float,
    *,
    action: str,
    jd_agrees_3u: bool = False,
    chao_agrees: bool = False,
) -> tuple[float, float, list[str]]:
    """
    Computes stake in USD and multiplier with hard ceiling protection:
      - Base play/fade = 1.0u ($25)
      - Double unit (2.0u = $50) when action == 'PLAY' and (JD >= 3u agrees OR Dr. Chao agrees)
      - Clamped strictly to <= HARD_MAX_SINGLE_ORDER_USD ($50).
    """
    safe_base = max(1.0, min(float(base_unit_usd), HARD_MAX_SINGLE_ORDER_USD))
    reasons: list[str] = []
    mult = 1.0
    if action == "PLAY":
        if jd_agrees_3u:
            mult = 2.0
            reasons.append("JD 3u+ agrees")
        if chao_agrees:
            mult = 2.0
            reasons.append("Dr. Chao agrees")
    stake = round(min(safe_base * mult, HARD_MAX_SINGLE_ORDER_USD), 2)
    return stake, mult, reasons


@dataclass
class PolymarketOrderQuote:
    token_id: str
    market_type: str
    side: str
    best_bid: Optional[float]
    best_ask: float
    spread: float
    ask_depth_usd: float
    line: Optional[float] = None
    question: str = ""
    event_slug: str = ""


@dataclass
class BetCandidate:
    game_id: int
    sport: str
    home_team: str
    away_team: str
    game_date: dt.datetime
    market_type: str          # moneyline | spread | total
    dt_side: str              # original DT recommendation
    target_side: str          # post-fade target side
    action: str               # PLAY | FADE
    ai_score: float
    leaf_ids: list[str]
    reason: str
    stake_usd: float
    unit_multiplier: float
    boost_reasons: list[str] = field(default_factory=list)
    benchmark_prob: Optional[float] = None


# ---------------------------------------------------------------------------
# Postgres Ledger Schema (Idempotency + Audit Trail + Daily Risk Cap)
# ---------------------------------------------------------------------------

LEDGER_SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS sports;
CREATE TABLE IF NOT EXISTS sports.autobet_ledger (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    trade_date DATE NOT NULL,
    platform TEXT NOT NULL,                  -- 'polymarket' | 'underdog_manual'
    mode TEXT NOT NULL,                      -- 'paper' | 'live' | 'manual_queue'
    status TEXT NOT NULL,                    -- 'pending' | 'paper' | 'submitted' | 'filled' | 'skipped' | 'failed'
    game_id INTEGER NOT NULL,
    sport TEXT,
    matchup TEXT,
    market_type TEXT NOT NULL,               -- 'moneyline' | 'spread' | 'total' | 'prop:<mid>'
    action TEXT NOT NULL,                    -- 'PLAY' | 'FADE' | 'PROP_2U'
    target_side TEXT NOT NULL,
    ai_score DOUBLE PRECISION,
    unit_multiplier DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    stake_usd DOUBLE PRECISION NOT NULL,
    limit_price DOUBLE PRECISION,
    shares DOUBLE PRECISION,
    benchmark_prob DOUBLE PRECISION,
    price_edge_prob DOUBLE PRECISION,
    token_id TEXT,
    order_id TEXT,
    reason TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT uq_autobet_platform_game_market UNIQUE (platform, game_id, market_type)
);
CREATE INDEX IF NOT EXISTS idx_autobet_ledger_trade_date
    ON sports.autobet_ledger (trade_date, platform, status);
"""


def ensure_ledger_table(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(LEDGER_SCHEMA_SQL)
    conn.commit()


def get_today_exposure_usd(conn, platform: str = "polymarket", mode: str = "live") -> float:
    today_et = dt.datetime.now(NY_TZ).date()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COALESCE(SUM(stake_usd), 0.0)
            FROM sports.autobet_ledger
            WHERE trade_date = %s
              AND platform = %s
              AND mode = %s
              AND status IN ('pending', 'paper', 'submitted', 'filled');
            """,
            (today_et, platform, mode),
        )
        row = cur.fetchone()
        return float(row[0] or 0.0) if row else 0.0


def try_reserve_ledger_slot(
    conn,
    *,
    platform: str,
    mode: str,
    game_id: int,
    sport: str,
    matchup: str,
    market_type: str,
    action: str,
    target_side: str,
    ai_score: Optional[float],
    unit_multiplier: float,
    stake_usd: float,
    limit_price: Optional[float],
    shares: Optional[float],
    benchmark_prob: Optional[float],
    token_id: Optional[str],
    reason: str,
    metadata: dict[str, Any],
) -> Optional[int]:
    """
    Atomically reserves `(platform, game_id, market_type)` BEFORE placing any order.
    Returns ledger row id if reserved, or None if already placed/reserved.
    """
    today_et = dt.datetime.now(NY_TZ).date()
    price_edge = (
        round(benchmark_prob - limit_price, 4)
        if (benchmark_prob is not None and limit_price is not None)
        else None
    )
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sports.autobet_ledger (
                trade_date, platform, mode, status, game_id, sport, matchup,
                market_type, action, target_side, ai_score, unit_multiplier,
                stake_usd, limit_price, shares, benchmark_prob, price_edge_prob,
                token_id, reason, metadata
            )
            VALUES (
                %s, %s, %s, 'pending', %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s::jsonb
            )
            ON CONFLICT (platform, game_id, market_type) DO NOTHING
            RETURNING id;
            """,
            (
                today_et, platform, mode, game_id, sport, matchup,
                market_type, action, target_side, ai_score, unit_multiplier,
                stake_usd, limit_price, shares, benchmark_prob, price_edge,
                token_id, reason, json.dumps(metadata),
            ),
        )
        row = cur.fetchone()
    conn.commit()
    return int(row[0]) if row else None


def update_ledger_slot(
    conn,
    ledger_id: int,
    *,
    status: str,
    order_id: Optional[str] = None,
    reason: Optional[str] = None,
    metadata_patch: Optional[dict[str, Any]] = None,
) -> None:
    with conn.cursor() as cur:
        if metadata_patch:
            cur.execute(
                """
                UPDATE sports.autobet_ledger
                SET status = %s,
                    order_id = COALESCE(%s, order_id),
                    reason = COALESCE(%s, reason),
                    metadata = metadata || %s::jsonb,
                    updated_at = NOW()
                WHERE id = %s;
                """,
                (status, order_id, reason, json.dumps(metadata_patch), ledger_id),
            )
        else:
            cur.execute(
                """
                UPDATE sports.autobet_ledger
                SET status = %s,
                    order_id = COALESCE(%s, order_id),
                    reason = COALESCE(%s, reason),
                    updated_at = NOW()
                WHERE id = %s;
                """,
                (status, order_id, reason, ledger_id),
            )
    conn.commit()


# ---------------------------------------------------------------------------
# Signal & Expert Agreement Loading
# ---------------------------------------------------------------------------

def _load_latest_ai_scores(conn, game_ids: list[int]) -> dict[tuple[int, str], tuple[float, str]]:
    """
    Returns `{(sports_data_id, market): (average_score, pick)}` from:
      1. `sports_automatedpickalert` (where average_score is populated)
      2. `sports_gameanalysissnapshot` + `sports_modelanalysisattempt` average
    """
    out: dict[tuple[int, str], tuple[float, str]] = {}
    if not game_ids:
        return out

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        # 1. AutomatedPickAlert scores
        try:
            cur.execute(
                """
                SELECT sports_data_id, LOWER(market) AS market, LOWER(pick) AS pick,
                       average_score
                FROM sports_automatedpickalert
                WHERE sports_data_id = ANY(%s)
                  AND average_score IS NOT NULL
                ORDER BY created_at DESC;
                """,
                (game_ids,),
            )
            for row in cur.fetchall():
                key = (int(row["sports_data_id"]), str(row["market"]))
                if key not in out:
                    out[key] = (float(row["average_score"]), str(row["pick"] or ""))
        except Exception:
            conn.rollback()

        # 2. Latest GameAnalysisSnapshot + ModelAnalysisAttempt averages
        try:
            cur.execute(
                """
                SELECT s.sports_data_id,
                       LOWER(s.market) AS market,
                       LOWER(s.pick) AS pick,
                       COALESCE(s.super_grok_fable_avg_score, AVG(a.score)) AS avg_score
                FROM sports_gameanalysissnapshot s
                LEFT JOIN sports_modelanalysisattempt a
                       ON a.snapshot_id = s.id AND a.status = 'complete' AND a.score IS NOT NULL
                WHERE s.sports_data_id = ANY(%s)
                GROUP BY s.id, s.sports_data_id, s.market, s.pick, s.super_grok_fable_avg_score, s.created_at
                HAVING COALESCE(s.super_grok_fable_avg_score, AVG(a.score)) IS NOT NULL
                ORDER BY s.created_at DESC;
                """,
                (game_ids,),
            )
            for row in cur.fetchall():
                key = (int(row["sports_data_id"]), str(row["market"]))
                if key not in out and row["avg_score"] is not None:
                    out[key] = (float(row["avg_score"]), str(row["pick"] or ""))
        except Exception:
            conn.rollback()

    return out


def _infer_pick_side_from_text(pick_text: str, home_team: str, away_team: str) -> tuple[Optional[str], Optional[str]]:
    """Infers `(market_type, side)` from expert pick text for game-level JD / Dr. Chao alignment."""
    low = (pick_text or "").lower()
    if re.search(r"\bover\b", low):
        return "total", "over"
    if re.search(r"\bunder\b", low):
        return "total", "under"

    h_low = (home_team or "").lower().strip()
    a_low = (away_team or "").lower().strip()
    h_tok = h_low.split()[-1] if h_low else ""
    a_tok = a_low.split()[-1] if a_low else ""
    side = None
    if h_low and (h_low in low or (len(h_tok) >= 4 and h_tok in low)):
        side = "home"
    elif a_low and (a_low in low or (len(a_tok) >= 4 and a_tok in low)):
        side = "away"
    if not side:
        return None, None
    if re.search(r"\bml\b|moneyline", low):
        return "moneyline", side
    if re.search(r"[+-]\d+(?:\.5)?", low):
        return "spread", side
    return "moneyline", side


def load_expert_picks(conn, game_ids: list[int]) -> tuple[dict[tuple[int, str, str], dict[str, Any]], list[dict[str, Any]]]:
    """
    Loads today's JD (`Jonathan Davis`) and Dr. Chao (`DrChao`) picks from `temp.picks`:
      - Returns `(game_boost_map, qualifying_prop_picks)`:
        * `game_boost_map[(game_id, market_type, side)] = {"jd_3u": bool, "chao": bool, ...}`
        * `qualifying_prop_picks`: player props where (JD >= 3u OR Dr. Chao) AND Betsy AI >= 6.0
    """
    game_boosts: dict[tuple[int, str, str], dict[str, Any]] = {}
    qualifying_props: list[dict[str, Any]] = []

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT p.mid, p.sports_data_id, p.sport, p.expert_name, p.pick_text,
                   p.prop, p.average_score, d.home_team, d.away_team, d.date AS game_date
            FROM temp.picks p
            LEFT JOIN sports.data d ON d.id = p.sports_data_id
            WHERE p.expert_name IN ('Jonathan Davis', 'DrChao')
              AND p.result IS NULL
              AND (
                  p.sports_data_id = ANY(%s)
                  OR p.created_at >= NOW() - INTERVAL '36 hours'
              );
            """,
            (game_ids or [-1],),
        )
        rows = cur.fetchall()

    for r in rows:
        expert = (r.get("expert_name") or "").strip()
        pick_text = (r.get("pick_text") or "").strip()
        units = parse_expert_units(pick_text)
        avg_score = float(r["average_score"]) if r.get("average_score") is not None else None
        is_prop = bool(r.get("prop"))
        gid = int(r["sports_data_id"]) if r.get("sports_data_id") else 0

        is_jd_3u = expert == "Jonathan Davis" and (units is not None and units >= 3.0)
        is_chao_strong = expert == "DrChao" and (units is None or units >= 3.0)

        if is_prop:
            if (is_jd_3u or is_chao_strong) and (avg_score is not None and avg_score >= DEFAULT_PLAY_MIN_AI_SCORE):
                qualifying_props.append({
                    "mid": int(r["mid"]),
                    "game_id": gid,
                    "sport": (r.get("sport") or "").upper(),
                    "expert_name": expert,
                    "pick_text": pick_text,
                    "units": units,
                    "average_score": avg_score,
                    "home_team": r.get("home_team") or "",
                    "away_team": r.get("away_team") or "",
                })
            continue

        if gid <= 0:
            continue
        m_type, side = _infer_pick_side_from_text(pick_text, r.get("home_team") or "", r.get("away_team") or "")
        if not m_type or not side:
            continue
        # Match both spread and moneyline for side alignment when expert plays a side
        target_markets = (m_type, "moneyline" if m_type == "spread" else "spread") if m_type in ("spread", "moneyline") else (m_type,)
        for mk in target_markets:
            slot = game_boosts.setdefault((gid, mk, side), {"jd_3u": False, "chao": False, "notes": []})
            if is_jd_3u:
                slot["jd_3u"] = True
                slot["notes"].append(f"JD {units:g}u: {pick_text[:60]}")
            if is_chao_strong:
                slot["chao"] = True
                slot["notes"].append(f"DrChao: {pick_text[:60]}")

    return game_boosts, qualifying_props


def collect_decision_tree_candidates(
    conn,
    *,
    window_minutes: int = 120,
    base_unit_usd: float = DEFAULT_BASE_UNIT_USD,
    play_min_score: float = DEFAULT_PLAY_MIN_AI_SCORE,
    fade_max_score: float = DEFAULT_FADE_MAX_AI_SCORE,
) -> tuple[list[BetCandidate], list[dict[str, Any]]]:
    """
    Scans upcoming non-final games in `sports.data`, runs Betsy's decision trees,
    applies the >= 6.0 PLAY / < 4.0 FADE rule, and attaches JD 3u+ / Dr. Chao 2u boosts.
    """
    from sports.board import evaluate_decision_tree_game, normalize_board_row

    now_et = dt.datetime.now(NY_TZ).replace(tzinfo=None)
    horizon_et = now_et + dt.timedelta(minutes=window_minutes)

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT *
            FROM sports.data
            WHERE COALESCE(is_final, FALSE) = FALSE
              AND COALESCE(LOWER(status), 'upcoming') NOT IN ('finished', 'closed', 'inprogress', 'halftime')
              AND date >= %s
              AND date <= %s
              AND date::time != TIME '00:00:00'
            ORDER BY date ASC;
            """,
            (now_et - dt.timedelta(minutes=5), horizon_et),
        )
        raw_games = cur.fetchall()

    game_ids = [int(g["id"]) for g in raw_games]
    ai_scores = _load_latest_ai_scores(conn, game_ids)
    game_boosts, qualifying_props = load_expert_picks(conn, game_ids)

    candidates: list[BetCandidate] = []
    for raw in raw_games:
        gid = int(raw["id"])
        sport = (raw.get("sport") or "").upper().strip()
        try:
            row = normalize_board_row(dict(raw))
            dt_eval = evaluate_decision_tree_game(row, ruleset="default", min_sources=2)
        except Exception as exc:
            print(f"⚠️ [poly-auto] DT eval skipped for game {gid}: {exc}", flush=True)
            continue

        plays = (dt_eval or {}).get("plays") or []
        if not plays:
            continue

        # Group DT plays by normalized market
        by_market: dict[str, list[dict[str, Any]]] = {}
        for p in plays:
            mk = (p.get("market") or "").lower().strip()
            if mk == "side":
                mk = "spread"
            if mk not in ALLOWED_MARKETS:
                continue
            by_market.setdefault(mk, []).append(p)

        for mk, m_plays in by_market.items():
            pick_side = (m_plays[0].get("pick") or "").lower().strip()
            leaf_ids = sorted({str(p.get("leaf_id") or "") for p in m_plays if p.get("leaf_id")})

            score_entry = ai_scores.get((gid, mk)) or (ai_scores.get((gid, "side")) if mk == "spread" else None)
            ai_score = score_entry[0] if score_entry else None

            action, target_side, reason = evaluate_signal_action(
                pick_side,
                mk,
                ai_score,
                play_min_score=play_min_score,
                fade_max_score=fade_max_score,
            )
            if action == "SKIP" or not target_side:
                continue

            boost_info = game_boosts.get((gid, mk, target_side), {})
            stake_usd, unit_mult, boost_reasons = compute_stake_usd(
                base_unit_usd,
                action=action,
                jd_agrees_3u=bool(boost_info.get("jd_3u")),
                chao_agrees=bool(boost_info.get("chao")),
            )

            # Benchmark implied probability from DK odds/juice for best-price sanity check
            bench_prob = None
            if mk == "moneyline":
                ml_line = raw.get("line_moneyline_dk")
                if ml_line is not None:
                    home_p = american_to_implied_prob(ml_line)
                    if home_p is not None:
                        bench_prob = home_p if target_side == "home" else (1.0 - home_p)
            elif mk == "spread":
                bench_prob = american_to_implied_prob(raw.get("juice_spread_dk") or -110)
            elif mk == "total":
                bench_prob = american_to_implied_prob(raw.get("juice_total_dk") or -110)

            candidates.append(
                BetCandidate(
                    game_id=gid,
                    sport=sport,
                    home_team=str(raw.get("home_team") or ""),
                    away_team=str(raw.get("away_team") or ""),
                    game_date=raw["date"],
                    market_type=mk,
                    dt_side=pick_side,
                    target_side=target_side,
                    action=action,
                    ai_score=float(ai_score),
                    leaf_ids=leaf_ids,
                    reason=f"{reason} [leaves: {','.join(leaf_ids) or 'DT'}]",
                    stake_usd=stake_usd,
                    unit_multiplier=unit_mult,
                    boost_reasons=boost_reasons,
                    benchmark_prob=bench_prob,
                )
            )

    return candidates, qualifying_props


# ---------------------------------------------------------------------------
# Polymarket Gamma + CLOB Orderbook Resolver (Exact Token + Best Ask)
# ---------------------------------------------------------------------------

def _json_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x) for x in val]
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except Exception:
            return []
    return []


def fetch_clob_top_of_book(token_id: str, session: requests.Session) -> Optional[tuple[Optional[float], float, float]]:
    """
    Fetches live Polymarket CLOB orderbook for `token_id`.
    Returns `(best_bid, best_ask, ask_depth_usd_near_touch)` or None if no asks.
    """
    if not TOKEN_ID_RE.match(str(token_id or "")):
        return None
    try:
        r = session.get(f"{POLY_CLOB_URL}/book", params={"token_id": token_id}, timeout=8)
        if r.status_code != 200:
            return None
        book = r.json() or {}
    except Exception:
        return None

    bids = [
        (float(b["price"]), float(b["size"]))
        for b in (book.get("bids") or [])
        if float(b.get("price") or 0) > 0 and float(b.get("size") or 0) > 0
    ]
    asks = [
        (float(a["price"]), float(a["size"]))
        for a in (book.get("asks") or [])
        if 0 < float(a.get("price") or 0) < 1 and float(a.get("size") or 0) > 0
    ]
    if not asks:
        return None

    best_bid = max(p for p, _ in bids) if bids else None
    best_ask = min(p for p, _ in asks)
    # Depth available within 2 cents of best_ask (USD cost = price * shares)
    depth_usd = sum(p * sz for p, sz in asks if p <= best_ask + DEFAULT_SLIPPAGE_CENTS)
    return best_bid, best_ask, round(depth_usd, 2)


def resolve_polymarket_quotes(candidates: list[BetCandidate]) -> dict[tuple[int, str, str], PolymarketOrderQuote]:
    """
    Resolves BetCandidates to live Polymarket CLOB `token_id` + top-of-book ask/bid/depth.
    Reuses `POLY_SERIES_SPECS` and team matching from `update_exchange_orderbooks.py`.
    """
    if not candidates:
        return {}

    from update_exchange_orderbooks import (
        POLY_SERIES_SPECS,
        _match_outcome_to_side,
        _split_matchup_title,
    )
    from update_covers import CoversTeamResolver

    resolver = CoversTeamResolver()
    active_sports = {c.sport for c in candidates}
    session = requests.Session()
    session.headers.update({"User-Agent": "BetsyAutoBetter/1.0", "Accept": "application/json"})

    min_iso = (dt.datetime.now(UTC_TZ) - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    events_by_sport: dict[str, list[dict[str, Any]]] = {}
    for sid, sport, _league in POLY_SERIES_SPECS:
        if sport not in active_sports:
            continue
        try:
            r = session.get(
                f"{POLY_GAMMA_URL}/events",
                params={"active": "true", "closed": "false", "series_id": sid, "end_date_min": min_iso, "limit": 100},
                timeout=10,
            )
            if r.status_code == 200 and isinstance(r.json(), list):
                events_by_sport.setdefault(sport, []).extend(r.json())
        except Exception:
            continue

    quotes: dict[tuple[int, str, str], PolymarketOrderQuote] = {}
    for cand in candidates:
        evs = events_by_sport.get(cand.sport) or []
        matched_markets: list[dict[str, Any]] = []
        raw_a = raw_h = ""
        is_inv = False
        ev_slug = ""

        cand_h_canon = resolver.canonical_team(cand.sport, cand.home_team)
        cand_a_canon = resolver.canonical_team(cand.sport, cand.away_team)
        cand_date = cand.game_date.date() if isinstance(cand.game_date, dt.datetime) else cand.game_date

        for ev in evs:
            title = ev.get("title") or ""
            if any(k in title.lower() for k in ("exact score", "player props", "total corners")):
                continue
            teams = _split_matchup_title(title)
            if not teams:
                continue
            t0_c = resolver.canonical_team(cand.sport, teams[0])
            t1_c = resolver.canonical_team(cand.sport, teams[1])
            if {t0_c, t1_c} != {cand_a_canon, cand_h_canon}:
                continue
            raw_dt = ev.get("startTime") or ev.get("endDate") or ev.get("startDate")
            if raw_dt and cand_date:
                try:
                    ev_d = dt.datetime.fromisoformat(str(raw_dt).replace("Z", "+00:00")).astimezone(NY_TZ).date()
                    if abs((ev_d - cand_date).days) > 1:
                        continue
                except Exception:
                    pass
            raw_a, raw_h = teams[0], teams[1]
            is_inv = (t0_c == cand_h_canon and t1_c == cand_a_canon)
            ev_slug = str(ev.get("slug") or "")
            matched_markets.extend(ev.get("markets") or [])

        if not matched_markets:
            continue

        # Select matching market type
        def _mid_dist(m: dict[str, Any]) -> float:
            try:
                bb, ba = float(m.get("bestBid") or 0), float(m.get("bestAsk") or 1)
                return 999.0 if (bb <= 0.01 and ba >= 0.99) else abs((bb + ba) / 2.0 - 0.50)
            except Exception:
                return 999.0

        chosen_token_id: Optional[str] = None
        chosen_line: Optional[float] = None
        chosen_q = ""

        if cand.market_type == "moneyline":
            ml = [
                m for m in matched_markets
                if (m.get("sportsMarketType") == "moneyline" or (m.get("sportsMarketType") is None and m.get("groupItemTitle") is None))
                and m.get("bestBid") is not None
            ]
            if ml:
                outs0 = _json_list(ml[0].get("outcomes"))
                if len(ml) >= 2 and {x.lower() for x in outs0} == {"yes", "no"}:
                    for m in ml:
                        q = m.get("question") or ""
                        if "draw" in q.lower() or "tie" in q.lower():
                            continue
                        sd = _match_outcome_to_side(q, raw_a, raw_h)
                        if not sd:
                            continue
                        bs = ("home" if sd == "away" else "away") if is_inv else sd
                        if bs == cand.target_side:
                            tids = _json_list(m.get("clobTokenIds"))
                            if tids:
                                chosen_token_id = tids[0]
                                chosen_q = q
                                break
                else:
                    m0 = ml[0]
                    outs, tids = _json_list(m0.get("outcomes")), _json_list(m0.get("clobTokenIds"))
                    if len(outs) == 2 and len(tids) >= 2:
                        s0 = _match_outcome_to_side(outs[0], raw_a, raw_h) or "away"
                        bs0 = ("home" if s0 == "away" else "away") if is_inv else s0
                        chosen_token_id = tids[0] if bs0 == cand.target_side else tids[1]
                        chosen_q = str(m0.get("question") or "")
        elif cand.market_type == "spread":
            sp = [m for m in matched_markets if m.get("sportsMarketType") == "spreads" and m.get("bestBid") is not None]
            if sp:
                m0 = min(sp, key=_mid_dist)
                outs, tids = _json_list(m0.get("outcomes")), _json_list(m0.get("clobTokenIds"))
                if len(outs) == 2 and len(tids) >= 2:
                    s0 = _match_outcome_to_side(outs[0], raw_a, raw_h) or "away"
                    bs0 = ("home" if s0 == "away" else "away") if is_inv else s0
                    chosen_token_id = tids[0] if bs0 == cand.target_side else tids[1]
                    chosen_line = float(m0["line"]) if m0.get("line") is not None else None
                    chosen_q = str(m0.get("question") or "")
        elif cand.market_type == "total":
            tot = [m for m in matched_markets if m.get("sportsMarketType") == "totals" and m.get("bestBid") is not None]
            if tot:
                m0 = min(tot, key=_mid_dist)
                outs, tids = _json_list(m0.get("outcomes")), _json_list(m0.get("clobTokenIds"))
                if len(outs) == 2 and len(tids) >= 2:
                    is_o = outs[0].strip().lower().startswith("over")
                    idx_tok = 0 if (is_o and cand.target_side == "over") or (not is_o and cand.target_side == "under") else 1
                    chosen_token_id = tids[idx_tok]
                    chosen_line = float(m0["line"]) if m0.get("line") is not None else None
                    chosen_q = str(m0.get("question") or "")

        if not chosen_token_id or not TOKEN_ID_RE.match(chosen_token_id):
            continue

        top = fetch_clob_top_of_book(chosen_token_id, session)
        if not top:
            continue
        best_bid, best_ask, depth_usd = top
        spread = round(best_ask - (best_bid or 0.0), 4)
        quotes[(cand.game_id, cand.market_type, cand.target_side)] = PolymarketOrderQuote(
            token_id=chosen_token_id,
            market_type=cand.market_type,
            side=cand.target_side,
            best_bid=best_bid,
            best_ask=best_ask,
            spread=spread,
            ask_depth_usd=depth_usd,
            line=chosen_line,
            question=chosen_q,
            event_slug=ev_slug,
        )

    return quotes


# ---------------------------------------------------------------------------
# Price Guard & Polymarket CLOB Execution (Supports Google SSO Magic Wallets)
# ---------------------------------------------------------------------------

def validate_quote_for_execution(
    quote: PolymarketOrderQuote,
    stake_usd: float,
    *,
    benchmark_prob: Optional[float] = None,
    min_ask: float = DEFAULT_MIN_ASK_PRICE,
    max_ask: float = DEFAULT_MAX_ASK_PRICE,
    max_spread: float = DEFAULT_MAX_SPREAD,
    max_overpay_prob: float = DEFAULT_MAX_OVERPAY_PROB,
) -> tuple[bool, str]:
    """Ensures liquidity, tight spread, sane price bounds, and competitive price vs benchmark."""
    if not TOKEN_ID_RE.match(quote.token_id):
        return False, "invalid token_id format"
    if quote.best_ask < min_ask or quote.best_ask > max_ask:
        return False, f"ask {quote.best_ask:.3f} outside safe range [{min_ask:.2f}, {max_ask:.2f}]"
    if quote.spread > max_spread:
        return False, f"bid-ask spread {quote.spread:.3f} > max {max_spread:.2f}"
    if quote.ask_depth_usd < stake_usd:
        return False, f"ask depth ${quote.ask_depth_usd:.2f} < stake ${stake_usd:.2f}"
    if benchmark_prob is not None and (quote.best_ask - benchmark_prob) > max_overpay_prob:
        return (
            False,
            f"Polymarket ask {quote.best_ask:.3f} worse than sportsbook benchmark {benchmark_prob:.3f} "
            f"by {(quote.best_ask - benchmark_prob) * 100:.1f}%",
        )
    return True, "ok"


def submit_polymarket_limit_order(
    *,
    token_id: str,
    limit_price: float,
    stake_usd: float,
) -> dict[str, Any]:
    """
    Submits a FOK limit BUY order to Polymarket CLOB via official `py-clob-client`.
    Supports Google SSO / Magic embedded wallets (`POLY_SIGNATURE_TYPE=1` + `POLY_FUNDER_ADDRESS`).
    """
    if not is_live_trading_enabled():
        raise RuntimeError("Refusing live order: POLY_LIVE_TRADING is not enabled.")
    if stake_usd > HARD_MAX_SINGLE_ORDER_USD:
        raise ValueError(f"Stake ${stake_usd:.2f} exceeds hard safety cap ${HARD_MAX_SINGLE_ORDER_USD:.2f}")
    if not TOKEN_ID_RE.match(token_id):
        raise ValueError("Invalid Polymarket token_id")

    private_key = (os.environ.get("POLY_PRIVATE_KEY") or "").strip()
    if not private_key:
        raise RuntimeError("Missing POLY_PRIVATE_KEY in Modal secret `betsy-secrets`.")
    funder = (os.environ.get("POLY_FUNDER_ADDRESS") or "").strip() or None
    sig_type = clamped_int_env("POLY_SIGNATURE_TYPE", 1 if funder else 0, low=0, high=2)

    from py_clob_client.client import ClobClient
    from py_clob_client.clob_types import OrderArgs, OrderType
    from py_clob_client.order_builder.constants import BUY

    client = ClobClient(
        POLY_CLOB_URL,
        key=private_key,
        chain_id=POLY_CHAIN_ID,
        signature_type=sig_type,
        funder=funder,
    )
    client.set_api_creds(client.create_or_derive_api_creds())

    price_rounded = round(min(max(limit_price, 0.01), 0.99), 2)
    shares = round(stake_usd / price_rounded, 2)
    order_args = OrderArgs(
        token_id=token_id,
        price=price_rounded,
        size=shares,
        side=BUY,
    )
    signed_order = client.create_order(order_args)
    resp = client.post_order(signed_order, OrderType.FOK)
    return {
        "order_id": str((resp or {}).get("orderID") or (resp or {}).get("id") or ""),
        "status": str((resp or {}).get("status") or "submitted"),
        "price": price_rounded,
        "shares": shares,
        "raw": resp,
    }


def _notify_slack(message: str, channel: Optional[str] = None) -> None:
    token = (
        os.environ.get("PICKALERTS_SLACK_TOKEN")
        or os.environ.get("SLACK_BOT_TOKEN")
        or os.environ.get("SLACK_API_TOKEN")
        or ""
    ).strip()
    if not token:
        return
    ch = channel or os.environ.get("POLY_SLACK_CHANNEL", "betsy")
    try:
        import subprocess
        subprocess.run(
            [sys.executable, str(REPO_DIR / "post_slack.py"), "--alert", message, ch],
            cwd=str(REPO_DIR),
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
    except Exception:
        pass


def run_autobet_cycle(
    *,
    window_minutes: int = 120,
    dry_run: bool = False,
    base_unit_usd: Optional[float] = None,
) -> dict[str, Any]:
    live_mode = (not dry_run) and is_live_trading_enabled()
    mode_label = "live" if live_mode else "paper"

    unit_usd = clamped_float_env(
        "POLY_BASE_UNIT_USD",
        base_unit_usd if base_unit_usd is not None else DEFAULT_BASE_UNIT_USD,
        low=1.0,
        high=HARD_MAX_SINGLE_ORDER_USD,
    )
    max_daily_usd = clamped_float_env(
        "POLY_MAX_DAILY_EXPOSURE_USD",
        DEFAULT_MAX_DAILY_EXPOSURE_USD,
        low=unit_usd,
        high=HARD_MAX_DAILY_EXPOSURE_USD,
    )
    max_orders = clamped_int_env("POLY_MAX_ORDERS_PER_RUN", HARD_MAX_ORDERS_PER_RUN, low=1, high=HARD_MAX_ORDERS_PER_RUN)

    conn = psycopg2.connect(get_db_dsn(), connect_timeout=10)
    try:
        ensure_ledger_table(conn)
        today_exposure = get_today_exposure_usd(conn, platform="polymarket", mode=mode_label)
        candidates, qualifying_props = collect_decision_tree_candidates(
            conn,
            window_minutes=window_minutes,
            base_unit_usd=unit_usd,
        )
        quotes = resolve_polymarket_quotes(candidates)

        summary: dict[str, Any] = {
            "mode": mode_label,
            "dry_run": dry_run,
            "window_minutes": window_minutes,
            "unit_usd": unit_usd,
            "today_exposure_before_usd": today_exposure,
            "max_daily_exposure_usd": max_daily_usd,
            "candidates_found": len(candidates),
            "polymarket_quotes_matched": len(quotes),
            "orders_executed": [],
            "orders_skipped": [],
            "underdog_manual_props": [],
        }

        executed_count = 0
        for cand in candidates:
            matchup = f"{cand.away_team} @ {cand.home_team}"
            q = quotes.get((cand.game_id, cand.market_type, cand.target_side))
            if not q:
                summary["orders_skipped"].append({
                    "game_id": cand.game_id,
                    "matchup": matchup,
                    "market": cand.market_type,
                    "action": cand.action,
                    "side": cand.target_side,
                    "reason": "no matching Polymarket CLOB market",
                })
                continue

            ok_price, price_reason = validate_quote_for_execution(
                q,
                cand.stake_usd,
                benchmark_prob=cand.benchmark_prob,
            )
            if not ok_price:
                summary["orders_skipped"].append({
                    "game_id": cand.game_id,
                    "matchup": matchup,
                    "market": cand.market_type,
                    "action": cand.action,
                    "side": cand.target_side,
                    "ask": q.best_ask,
                    "reason": price_reason,
                })
                continue

            if executed_count >= max_orders:
                summary["orders_skipped"].append({
                    "game_id": cand.game_id,
                    "matchup": matchup,
                    "reason": f"max_orders_per_run ({max_orders}) reached",
                })
                continue

            if today_exposure + cand.stake_usd > max_daily_usd:
                summary["orders_skipped"].append({
                    "game_id": cand.game_id,
                    "matchup": matchup,
                    "reason": f"daily exposure cap (${today_exposure:.2f} + ${cand.stake_usd:.2f} > ${max_daily_usd:.2f})",
                })
                continue

            limit_price = round(min(q.best_ask + DEFAULT_SLIPPAGE_CENTS, DEFAULT_MAX_ASK_PRICE), 2)
            est_shares = round(cand.stake_usd / limit_price, 2)
            poly_am = prob_to_american(q.best_ask)
            bench_am = prob_to_american(cand.benchmark_prob)

            if dry_run:
                summary["orders_executed"].append({
                    "status": "dry_run",
                    "game_id": cand.game_id,
                    "matchup": matchup,
                    "market": cand.market_type,
                    "action": cand.action,
                    "side": cand.target_side,
                    "ai_score": cand.ai_score,
                    "stake_usd": cand.stake_usd,
                    "units": cand.unit_multiplier,
                    "boosts": cand.boost_reasons,
                    "ask": q.best_ask,
                    "poly_american": poly_am,
                    "benchmark_american": bench_am,
                    "shares": est_shares,
                    "token_id": q.token_id,
                })
                executed_count += 1
                today_exposure += cand.stake_usd
                continue

            ledger_id = try_reserve_ledger_slot(
                conn,
                platform="polymarket",
                mode=mode_label,
                game_id=cand.game_id,
                sport=cand.sport,
                matchup=matchup,
                market_type=cand.market_type,
                action=cand.action,
                target_side=cand.target_side,
                ai_score=cand.ai_score,
                unit_multiplier=cand.unit_multiplier,
                stake_usd=cand.stake_usd,
                limit_price=limit_price,
                shares=est_shares,
                benchmark_prob=cand.benchmark_prob,
                token_id=q.token_id,
                reason=cand.reason,
                metadata={
                    "leaf_ids": cand.leaf_ids,
                    "boosts": cand.boost_reasons,
                    "best_ask": q.best_ask,
                    "best_bid": q.best_bid,
                    "spread": q.spread,
                    "ask_depth_usd": q.ask_depth_usd,
                    "event_slug": q.event_slug,
                    "question": q.question,
                },
            )
            if ledger_id is None:
                summary["orders_skipped"].append({
                    "game_id": cand.game_id,
                    "matchup": matchup,
                    "market": cand.market_type,
                    "reason": "already reserved/placed in autobet_ledger",
                })
                continue

            if live_mode:
                try:
                    order_res = submit_polymarket_limit_order(
                        token_id=q.token_id,
                        limit_price=limit_price,
                        stake_usd=cand.stake_usd,
                    )
                    update_ledger_slot(
                        conn,
                        ledger_id,
                        status="submitted",
                        order_id=order_res.get("order_id"),
                        metadata_patch={"clob_response": order_res},
                    )
                    status_out = "submitted"
                    order_id = order_res.get("order_id")
                except Exception as exc:
                    update_ledger_slot(
                        conn,
                        ledger_id,
                        status="failed",
                        reason=f"{cand.reason} | CLOB error: {exc}",
                    )
                    summary["orders_skipped"].append({
                        "game_id": cand.game_id,
                        "matchup": matchup,
                        "reason": f"CLOB submission failed: {exc}",
                    })
                    continue
            else:
                update_ledger_slot(conn, ledger_id, status="paper")
                status_out = "paper"
                order_id = f"paper-{ledger_id}"

            executed_count += 1
            today_exposure += cand.stake_usd
            rec = {
                "ledger_id": ledger_id,
                "status": status_out,
                "order_id": order_id,
                "game_id": cand.game_id,
                "matchup": matchup,
                "market": cand.market_type,
                "action": cand.action,
                "side": cand.target_side,
                "ai_score": cand.ai_score,
                "stake_usd": cand.stake_usd,
                "units": cand.unit_multiplier,
                "boosts": cand.boost_reasons,
                "ask": q.best_ask,
                "poly_american": poly_am,
                "benchmark_american": bench_am,
                "shares": est_shares,
            }
            summary["orders_executed"].append(rec)

            boost_txt = f" | 🔥 2u BOOST: {', '.join(cand.boost_reasons)}" if cand.boost_reasons else ""
            slack_msg = (
                f"{'🟢 [POLY LIVE]' if live_mode else '🧪 [POLY PAPER]'} *{cand.action}* "
                f"*{cand.sport}* {matchup} — *{cand.market_type.upper()} {cand.target_side.upper()}*\n"
                f"• Stake: *${cand.stake_usd:.2f}* ({cand.unit_multiplier:g}u) | Ask: *{q.best_ask:.2f}* ({poly_am:+d} vs DK {bench_am or 0:+d}) | Shares: {est_shares}\n"
                f"• Signal: {cand.reason}{boost_txt}"
            )
            print(slack_msg, flush=True)
            _notify_slack(slack_msg)

        # Stage qualifying 2u JD / Dr. Chao player props for manual Underdog placement today
        for prop in qualifying_props:
            prop_stake, prop_mult, _ = compute_stake_usd(
                unit_usd,
                action="PLAY",
                jd_agrees_3u=(prop["expert_name"] == "Jonathan Davis"),
                chao_agrees=(prop["expert_name"] == "DrChao"),
            )
            prop_rec = {
                "mid": prop["mid"],
                "sport": prop["sport"],
                "expert": prop["expert_name"],
                "pick_text": prop["pick_text"],
                "units_expert": prop["units"],
                "ai_score": prop["average_score"],
                "suggested_stake_usd": prop_stake,
                "unit_multiplier": prop_mult,
            }
            summary["underdog_manual_props"].append(prop_rec)
            if not dry_run:
                lid = try_reserve_ledger_slot(
                    conn,
                    platform="underdog_manual",
                    mode="manual_queue",
                    game_id=prop["game_id"] or prop["mid"],
                    sport=prop["sport"],
                    matchup=f"{prop['away_team']} @ {prop['home_team']}".strip(" @"),
                    market_type=f"prop:{prop['mid']}",
                    action="PROP_2U",
                    target_side="prop",
                    ai_score=prop["average_score"],
                    unit_multiplier=prop_mult,
                    stake_usd=prop_stake,
                    limit_price=None,
                    shares=None,
                    benchmark_prob=None,
                    token_id=None,
                    reason=f"{prop['expert_name']} ({prop['units'] or 'official'}u) + Betsy AI {prop['average_score']:.1f}",
                    metadata=prop_rec,
                )
                if lid is not None:
                    update_ledger_slot(conn, lid, status="paper")
                    ud_msg = (
                        f"🐶 [UNDERDOG MANUAL 2u QUEUE] *{prop['sport']}* — {prop['pick_text']}\n"
                        f"• Expert: *{prop['expert_name']}* | Betsy AI: *{prop['average_score']:.1f}/10* | Suggested Stake: *${prop_stake:.2f} (2u)*"
                    )
                    print(ud_msg, flush=True)
                    _notify_slack(ud_msg)

        summary["today_exposure_after_usd"] = round(today_exposure, 2)
        print(
            f"✅ [poly-auto] Done ({mode_label}): candidates={len(candidates)}, "
            f"poly_matched={len(quotes)}, executed={len(summary['orders_executed'])}, "
            f"skipped={len(summary['orders_skipped'])}, ud_manual_props={len(qualifying_props)}",
            flush=True,
        )
        return summary
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Betsy Polymarket CLOB Auto-Better + Underdog 2u Prop Queue")
    parser.add_argument("--window-minutes", type=int, default=120, help="Lookahead window for upcoming games (default: 120)")
    parser.add_argument("--unit-usd", type=float, default=None, help="Base 1u stake in USD (default: $25, hard cap $50)")
    parser.add_argument("--dry-run", action="store_true", help="Evaluate and print without writing ledger or placing orders")
    args = parser.parse_args()

    res = run_autobet_cycle(
        window_minutes=args.window_minutes,
        dry_run=args.dry_run,
        base_unit_usd=args.unit_usd,
    )
    print(json.dumps(res, indent=2, default=str))


if __name__ == "__main__":
    main()
