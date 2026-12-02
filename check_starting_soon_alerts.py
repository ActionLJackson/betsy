#!/usr/bin/env python3
"""
check_starting_soon_alerts.py

Checks upcoming games starting within < 45 minutes for qualifying play criteria:
0. Decision Tree leaves (Multi-Sport, Health, Tennis, EuroLeague, PlayerProps, CBB Hot-Pockets)
0B. Betsy Pre-AI Composite Score [B] >= Sport/Market Floor (NFL/NBA >=44, NHL ML >=36, Totals/MLB/CBB >=50, CFB >=53)
1. Combined Side Gap / Num Sources > 25.0
2. Total Combined Gap / Num Sources > 17.5
3. Combined Team Total (TT) Gap / Num Sources > 35.0

Filters:
- Ignores Boxing/Combat/CBASE sports (sport_prefix in BOX, BOXING, CBASE).
- Requires Pikkit data present (pk_id IS NOT NULL or tickets_pk / total_wagered_pk present).
- Requires Minimum $30,000 Volume ($15,000 for Tennis; no volume threshold for Soccer).

Runs all AI models (OpenAI, Gemini, GPT-OSS) via create_snapshot/run_attempts on qualifying games.
Populates Betsy Analysis Queue & snapshot DB records.
Includes Average AI Score & clickable URL (https://gpt-bet.com/betsy/analysis/uuid) in Slack alerts.
Deduplicates alerts using sent_starting_soon_alerts.json.
"""

import sys
import os
import time
import threading
import json
import math
import argparse
import subprocess
from datetime import datetime, timedelta

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
DJANGO_DIR = os.path.join(REPO_DIR, "django")
if DJANGO_DIR not in sys.path:
    sys.path.insert(0, DJANGO_DIR)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")
os.environ["VSIN_CRON_ENABLED"] = "0"
os.environ["RUN_ALL_CRON"] = "0"

try:
    import django
    django.setup()
    from django.db import connection
    from django.utils import timezone
    from sports.board import (
        normalize_board_row,
        attach_vsin_picks,
        attach_health_grades,
        attach_composite_scores,
        evaluate_composite_threshold_plays,
        evaluate_decision_tree_game,
        impute_three_way_soccer_moneyline,
        is_nba_preseason_game,
    )
    from sports.models import ModelAnalysisAttempt
    from sports.analysis import (
        create_snapshot,
        get_or_create_shared_snapshot,
        create_attempt,
        latest_attempts,
        run_attempts,
        launch_attempts,
        generate_and_save_ai_summary,
        is_grok_disabled,
        PROVIDER_ORDER,
        MAIN_PROVIDERS,
    )
    from sports.auto_alerts import provider_results, successful_scores
except Exception:
    import datetime
    import psycopg2
    from types import ModuleType
    from unittest.mock import MagicMock

    real_conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
    connection = real_conn
    django_mod = ModuleType('django')
    django_db = ModuleType('django.db')
    django_db.connection = real_conn
    django_mod.db = django_db
    sys.modules['django'] = django_mod
    sys.modules['django.db'] = django_db
    for m in ['django.utils', 'django.utils.timezone', 'django.conf', 'sports.models']:
        sys.modules[m] = MagicMock()
    timezone = MagicMock()
    timezone.now = lambda: datetime.datetime.now(datetime.timezone.utc)
    from sports.board import (
        normalize_board_row,
        attach_vsin_picks,
        attach_health_grades,
        attach_composite_scores,
        evaluate_composite_threshold_plays,
        evaluate_decision_tree_game,
        impute_three_way_soccer_moneyline,
        is_nba_preseason_game,
    )
    ModelAnalysisAttempt = MagicMock()
    def create_snapshot(*args, **kwargs): return MagicMock()
    def create_attempt(*args, **kwargs): return MagicMock()
    def latest_attempts(*args, **kwargs): return {}
    def run_attempts(*args, **kwargs): return None
    def launch_attempts(*args, **kwargs): return None
    def is_grok_disabled(*args, **kwargs): return True
    PROVIDER_ORDER = []
    MAIN_PROVIDERS = ("openai", "gemini", "gpt_oss")
    def provider_results(*args, **kwargs): return []
    def successful_scores(*args, **kwargs): return []

STATE_FILE = os.path.join(REPO_DIR, "sent_starting_soon_alerts.json")
EXCLUDED_SPORTS = set()
MIN_VOLUME_THRESHOLD = 30000.0
TENNIS_MIN_VOLUME_THRESHOLD = 15000.0


def load_sent_state():
    if os.path.isfile(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"Warning: Could not read {STATE_FILE}: {e}")
    return {}


def save_sent_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        print(f"Error saving {STATE_FILE}: {e}")


def classify_pick_type(market):
    """
    Classifies a market key into one of the 3 primary pick types:
    'side', 'total', 'team_total'.
    """
    m = (market or "").lower().strip()
    if m in ("spread", "moneyline", "side"):
        return "side"
    elif m in ("total",):
        return "total"
    elif m in ("team_total", "tt"):
        return "team_total"
    return m


def is_pick_type_already_sent(sent_state, game_id, pick_type, market_type=None, pick_key=None, group=None):
    """
    Checks whether an alert for this game and pick_type ('side', 'total', 'team_total')
    has already been sent, enforcing strictly at most one alert per pick_type per game.
    """
    if not sent_state or game_id is None:
        return False

    pt = classify_pick_type(pick_type or market_type)
    if f"{game_id}_picktype_{pt}" in sent_state:
        return True

    if market_type and pick_key and f"{game_id}_{market_type}_{pick_key}" in sent_state:
        return True

    if pt == "side":
        side_legacy_keys = (
            f"{game_id}_spread_home",
            f"{game_id}_spread_away",
            f"{game_id}_moneyline_home",
            f"{game_id}_moneyline_away",
            f"{game_id}_side_25",
            f"{game_id}_sp_74",
            f"{game_id}_ml_74",
        )
        if any(k in sent_state for k in side_legacy_keys):
            return True
        side_prefixes = (
            f"{game_id}_spread_",
            f"{game_id}_moneyline_",
            f"{game_id}_dt_spread_",
            f"{game_id}_dt_moneyline_",
            f"{game_id}_comp_spread_",
            f"{game_id}_comp_moneyline_",
            f"{game_id}_soc_ml_",
            f"{game_id}_soc_sp_",
        )
        if any(str(k).startswith(side_prefixes) for k in sent_state):
            return True
    elif pt == "total":
        total_legacy_keys = (
            f"{game_id}_total_over",
            f"{game_id}_total_under",
            f"{game_id}_total_17.5",
        )
        if any(k in sent_state for k in total_legacy_keys):
            return True
        total_prefixes = (
            f"{game_id}_total_",
            f"{game_id}_dt_total_",
            f"{game_id}_comp_total_",
            f"{game_id}_soc_tot_",
        )
        if any(str(k).startswith(total_prefixes) for k in sent_state):
            return True
    elif pt == "team_total":
        if f"{game_id}_tt_35" in sent_state:
            return True
        tt_prefixes = (
            f"{game_id}_team_total_",
            f"{game_id}_dt_team_total_",
        )
        if any(str(k).startswith(tt_prefixes) for k in sent_state):
            return True

    if group and all(t.get("key") in sent_state for t in group):
        return True

    return False


def group_triggers_by_pick_type(triggers):
    """
    Groups candidate triggers by pick_type ('side', 'total', 'team_total') so that
    each game emits at most ONE alert per pick_type (combining spread and moneyline
    triggers under 'side').
    Returns list of tuples: (pick_type, market_type, pick_key, primary_trig, aligned_group, all_bucket_triggers).
    """
    buckets = {}
    for trig in triggers:
        m_k = trig.get("market_key", "")
        pt = classify_pick_type(m_k)
        if pt not in buckets:
            buckets[pt] = []
        buckets[pt].append(trig)

    results = []
    for pt, bucket in buckets.items():
        primary_trig = bucket[0]
        health_trigs = [t for t in bucket if t.get("type") == "decision_tree" and t.get("is_health")]
        dt_trig = (
            next((t for t in health_trigs if t.get("leaf_id") == "H10"), None)
            or (health_trigs[0] if health_trigs else None)
            or next((t for t in bucket if t.get("type") == "decision_tree"), None)
        )
        if dt_trig:
            primary_trig = dt_trig
        else:
            comp_trigs = [
                t for t in bucket
                if t.get("is_composite") or str(t.get("type") or "").startswith("composite_")
            ]
            if comp_trigs:
                primary_trig = max(comp_trigs, key=lambda t: int(t.get("composite_score") or 0))

        market_type = primary_trig.get("market_key", "")
        pick_key = primary_trig.get("pick_key", "")
        aligned_group = [t for t in bucket if t.get("pick_key", "") == pick_key] or [primary_trig]
        results.append((pt, market_type, pick_key, primary_trig, aligned_group, bucket))

    return results


def does_snapshot_match_pick(snapshot, target_market, target_pick):
    """
    Determines if an existing snapshot matches the candidate alert's pick type
    and selection (side vs side on same team, total vs total in same direction,
    team_total vs team_total for same team & direction).
    """
    if not snapshot:
        return False

    target_type = classify_pick_type(target_market)
    snap_type = classify_pick_type(getattr(snapshot, "market", ""))

    # Must be the exact same pick type: side, total, or team_total
    if target_type != snap_type:
        return False

    snap_p = (getattr(snapshot, "pick", "") or "").lower().strip()
    tgt_p = (target_pick or "").lower().strip()

    if target_type == "side":
        # Both must be on the same team (both "home" or both "away")
        return snap_p == tgt_p
    elif target_type == "total":
        # Both must be "over" or both "under"
        return snap_p == tgt_p
    elif target_type == "team_total":
        if snap_p == tgt_p:
            return True
        snap_home = "home" in snap_p
        tgt_home = "home" in tgt_p
        snap_over = "over" in snap_p
        tgt_over = "over" in tgt_p
        return (snap_home == tgt_home) and (snap_over == tgt_over)

    return snap_p == tgt_p


def is_recent_snapshot(snapshot, game_date=None, now=None, max_age_hours=1.0):
    """
    Checks if a snapshot is recent:
    1. Created within max_age_hours of current time (now).
    2. If game_date is available, created within max_age_hours of gametime.
    """
    if not snapshot or not getattr(snapshot, "created_at", None):
        return False

    if now is None:
        try:
            now = timezone.now()
        except Exception:
            now = datetime.now()

    created_at = snapshot.created_at
    try:
        if timezone.is_naive(created_at):
            created_at = timezone.make_aware(created_at, timezone.utc)
    except Exception:
        pass

    try:
        if timezone.is_naive(now):
            now = timezone.make_aware(now, timezone.utc)
    except Exception:
        pass

    # Ensure snapshot was created within max_age_hours from current time
    if (now - created_at) > timedelta(hours=max_age_hours):
        return False

    # Ensure snapshot was created within max_age_hours of gametime
    if game_date:
        g_date = game_date
        if isinstance(g_date, str):
            try:
                g_date = datetime.fromisoformat(g_date.replace("Z", "+00:00"))
            except Exception:
                g_date = None
        if isinstance(g_date, datetime):
            try:
                if timezone.is_naive(g_date):
                    g_date = timezone.make_aware(g_date, timezone.utc)
            except Exception:
                pass
            # Created no earlier than max_age_hours before gametime
            if created_at < (g_date - timedelta(hours=max_age_hours)):
                return False
            # Also guard against snapshots created long after game kickoff (>3h to allow court/rain delays)
            if created_at > (g_date + timedelta(hours=3)):
                return False

    return True


def get_seconds_to_start(game_dt, now_dt=None):
    """
    Computes seconds remaining until game start time, safely handling naive vs aware datetimes.
    """
    if not game_dt:
        return 0.0
    if now_dt is None:
        try:
            now_dt = timezone.now()
        except Exception:
            now_dt = datetime.now()
    if isinstance(game_dt, str):
        try:
            game_dt = datetime.fromisoformat(game_dt.replace("Z", "+00:00"))
        except Exception:
            return 0.0
    if isinstance(game_dt, datetime):
        try:
            if timezone.is_aware(game_dt) and timezone.is_naive(now_dt):
                game_dt = timezone.make_naive(game_dt)
            elif timezone.is_naive(game_dt) and timezone.is_aware(now_dt):
                now_dt = timezone.make_naive(now_dt)
        except Exception:
            pass
        try:
            return (game_dt - now_dt).total_seconds()
        except Exception:
            return 0.0
    return 0.0


def is_three_models_summary_complete(snapshot, summary_text=None):
    """
    Checks if the 3 main models (OpenAI, Gemini, GPT-OSS) have completed their
    analyses and generated an AI summary.
    Returns True if:
    1. snapshot exists.
    2. None of the 3 main models ('openai', 'gemini', 'gpt_oss') are actively
       pending or running.
    3. At least one completed main model attempt exists.
    4. summary_text (or snapshot.ai_summary) is non-empty and does NOT contain
       'Analysis is currently ongoing'.
    """
    if not snapshot:
        return False

    try:
        # Check if any main model attempt is still pending or running
        has_active_main = ModelAnalysisAttempt.objects.filter(
            snapshot=snapshot,
            provider__in=MAIN_PROVIDERS,
            status__in=[ModelAnalysisAttempt.STATUS_PENDING, ModelAnalysisAttempt.STATUS_RUNNING]
        ).exists()
        if has_active_main:
            return False

        # Check if at least one completed main model attempt exists
        has_completed_main = ModelAnalysisAttempt.objects.filter(
            snapshot=snapshot,
            provider__in=MAIN_PROVIDERS,
            status=ModelAnalysisAttempt.STATUS_COMPLETE
        ).exists()
        if not has_completed_main:
            return False
    except Exception as exc:
        print(f"Warning: Error checking attempt status for snapshot {getattr(snapshot, 'pk', None)}: {exc}")
        return False

    summary = (summary_text or getattr(snapshot, "ai_summary", "") or "").strip()
    if not summary or "Analysis is currently ongoing" in summary or "analysis is ongoing" in summary.lower():
        return False

    return True


def get_market_averages(board_row, market_keys):
    """
    Extract cash and ticket values from specific market keys (e.g. ['spread'], ['moneyline'], ['total'], ['spread', 'moneyline'])
    and return formatted average strings (avg_cash, avg_tickets).
    """
    cashes = []
    tickets = []
    markets_by_key = {m["key"]: m for m in board_row.get("markets", [])}
    for key in market_keys:
        m_obj = markets_by_key.get(key)
        if not m_obj:
            continue
        for s in m_obj.get("sources", []):
            c_val = s.get("cash")
            t_val = s.get("tickets")
            if c_val is not None:
                try:
                    cashes.append(float(c_val))
                except (ValueError, TypeError):
                    pass
            if t_val is not None:
                try:
                    tickets.append(float(t_val))
                except (ValueError, TypeError):
                    pass

    avg_cash = f"{sum(cashes)/len(cashes):.0f}%" if cashes else ""
    avg_tickets = f"{sum(tickets)/len(tickets):.0f}%" if tickets else ""
    return avg_cash, avg_tickets


def compute_oriented_lm_pct(raw_game, market_key, pick_key):
    """
    Computes the pick-oriented Pikkit line movement percentage from `sports.data`
    columns (`lm_spread_change_pk`, `lm_ml_change_pk`, `lm_total_change_pk`).

    In `sports.data`, `lm_spread_change_pk` and `lm_ml_change_pk` are oriented so
    `+` = moved toward HOME and `-` = moved toward AWAY; `lm_total_change_pk` is
    oriented so `+` = moved toward OVER and `-` = moved toward UNDER.

    Returns (oriented_lm: float, has_lm: bool) where:
      - `oriented_lm > 0` means line moved WITH the pick (steam / aligned movement)
      - `oriented_lm < 0` means line moved AGAINST the pick (Reverse Line Movement / RLM)
    """
    if not isinstance(raw_game, dict):
        return 0.0, False

    m_key = (market_key or "").lower().strip()
    p_key = (pick_key or "").lower().strip()

    raw_val = None
    is_total_axis = False
    if m_key == "total":
        raw_val = raw_game.get("lm_total_change_pk")
        is_total_axis = True
    elif m_key == "moneyline":
        raw_val = raw_game.get("lm_ml_change_pk")
        if raw_val is None:
            raw_val = raw_game.get("lm_spread_change_pk")
    elif m_key in ("team_total", "tt"):
        if raw_game.get("lm_total_change_pk") is not None:
            raw_val = raw_game.get("lm_total_change_pk")
            is_total_axis = True
        else:
            raw_val = raw_game.get("lm_spread_change_pk")
    else:
        raw_val = raw_game.get("lm_spread_change_pk")
        if raw_val is None:
            raw_val = raw_game.get("lm_ml_change_pk")

    if raw_val is None or str(raw_val).strip() in ("", "None", "nan"):
        return 0.0, False

    try:
        f_val = float(raw_val)
    except (ValueError, TypeError):
        return 0.0, False

    if is_total_axis:
        oriented = f_val if "over" in p_key else -f_val
    else:
        oriented = f_val if "home" in p_key else -f_val

    return round(oriented, 1), True


def format_alert_lm_rlm_label(raw_game, market_key, pick_key, markets=None):
    """
    Formats the pick-oriented LM% / RLM% string for Slack alert cards (`pk_move:`),
    so users can immediately see whether a play has Steam (`LM`) or Reverse Line
    Movement (`RLM`) without clicking through.
    """
    oriented_lm, has_lm = compute_oriented_lm_pct(raw_game, market_key, pick_key)
    if has_lm:
        avg_pick_tix = None
        if isinstance(markets, dict):
            m_obj = markets.get((market_key or "").lower().strip()) or {}
            tix_vals = [float(s["tickets"]) for s in m_obj.get("sources", []) if s.get("tickets") is not None]
            if tix_vals:
                raw_avg_tix = sum(tix_vals) / len(tix_vals)
                p_low = (pick_key or "").lower().strip()
                if (market_key or "").lower().strip() == "total":
                    avg_pick_tix = raw_avg_tix if "over" in p_low else (100.0 - raw_avg_tix)
                else:
                    # Board source tickets are Away %
                    avg_pick_tix = (100.0 - raw_avg_tix) if "home" in p_low else raw_avg_tix

        if oriented_lm < -0.05:
            return f"{oriented_lm:+.1f}% RLM (Against Move)"
        if oriented_lm >= 1.95 and avg_pick_tix is not None and avg_pick_tix < 50.0:
            return f"{oriented_lm:+.1f}% RLM/Steam (With Pick vs {100.0 - avg_pick_tix:.0f}% Public Tickets)"
        if oriented_lm >= 2.0:
            return f"{oriented_lm:+.1f}% LM (Steam)"
        if oriented_lm > 0.05:
            return f"{oriented_lm:+.1f}% LM (With Move)"
        return "0.0% LM (Flat)"

    if isinstance(raw_game, dict):
        return str(raw_game.get("line_movement_pk") or raw_game.get("pk_move") or "").strip()
    return ""


def extract_provider_score_map(results):
    """
    Extracts a `{provider: float_score}` dictionary from either `provider_results(snapshot)`
    list of dicts or a raw dict of scores.
    """
    score_map = {}
    if isinstance(results, dict):
        for k, v in results.items():
            if v is not None:
                try:
                    score_map[str(k).lower()] = float(v)
                except (ValueError, TypeError):
                    pass
    elif isinstance(results, (list, tuple)):
        for item in results:
            if not isinstance(item, dict):
                continue
            prov = str(item.get("provider") or "").lower().strip()
            sc = item.get("score")
            status = str(item.get("status") or "complete").lower()
            if prov and sc is not None and status in ("complete", "completed", "ok", ""):
                try:
                    score_map[prov] = float(sc)
                except (ValueError, TypeError):
                    pass
    if "oss" in score_map and "gpt_oss" not in score_map:
        score_map["gpt_oss"] = score_map["oss"]
    return score_map


def evaluate_sport_channel_qualification(
    sport_prefix,
    market_type,
    pick_key,
    avg_score_num,
    results=None,
    markets=None,
    raw_game=None,
    group=None,
):
    """
    Evaluates global and sport-specific accuracy gates to decide whether an alert
    qualifies for the primary `#<sport>` channel (`True`) or should be gated to
    `#betsy-knn` (`False`).

    Global rules (A1 & A2):
      - A1: Block GPT-OSS solo-carry when both OpenAI and Gemini scored and
            `Avg(OpenAI, Gemini) < 7.0`.
      - A2: Block synthetic `team_total` outside `NFL`.
    Per-sport rules (B1 - B4):
      - B1 (`SOC`): Spread/ML gap must be `< 35` and `oriented_lm < +2.0%`.
      - B2 (`NHL`): Only `moneyline` and `total` (no puckline `spread` or `team_total`), `avg_score >= 7.11`.
      - B3 (`NFL`): `spread`, `total`, or `team_total` (no standalone `moneyline`),
                    `avg_score >= 7.11` OR (`Avg(OpenAI, Gemini) >= 7.0` and `AvgGap/Src >= 20`).
      - B4 (`CFB`): `spread` or `total` only, `oriented_lm >= 0.0%` (no negative RLM), `avg_score >= 7.11`.
      - B4 (`NBA`): `avg_score >= 7.11` and (`Gemini >= 7.5` or `AvgGap/Src >= 20`).
    """
    sp = (sport_prefix or "").upper().strip()
    mkt = (market_type or "").lower().strip()
    pck = (pick_key or "").lower().strip()
    score_map = extract_provider_score_map(results)
    openai_sc = score_map.get("openai")
    gemini_sc = score_map.get("gemini")

    # Global A2: Non-NFL Team Totals -> #betsy-knn
    if mkt in ("team_total", "tt") and not sp.startswith("NFL"):
        return False, f"non-NFL team_total gated to #betsy-knn ({sp})"

    # Compute market gap and Avg Gap / Source
    markets = markets or {}
    m_obj = markets.get(mkt) or {}
    m_gap = abs(float(m_obj.get("combined_gap") or 0.0))
    m_src = int(m_obj.get("source_count") or 0)
    sp_gap = abs(float((markets.get("spread") or {}).get("combined_gap") or 0.0))
    ml_gap = abs(float((markets.get("moneyline") or {}).get("combined_gap") or 0.0))
    sp_src = int((markets.get("spread") or {}).get("source_count") or 0)
    ml_src = int((markets.get("moneyline") or {}).get("source_count") or 0)
    side_comb_gap = sp_gap + ml_gap
    side_src = max(sp_src, ml_src, 1)

    if m_src > 0 and m_gap > 0:
        avg_gap_per_src = m_gap / m_src
    elif mkt in ("spread", "moneyline") and side_comb_gap > 0:
        avg_gap_per_src = side_comb_gap / side_src
    else:
        avg_gap_per_src = 0.0

    oriented_lm, _ = compute_oriented_lm_pct(raw_game, mkt, pck)
    vol_val = float((raw_game or {}).get("total_wagered_pk") or 0.0) if isinstance(raw_game, dict) else None

    # Consult 45d auto-incorporated rule overrides (3x-in-a-row consensus)
    relax_keys = set()
    eff_ai_floor = 7.11
    try:
        from sport_auto_rules import check_sport_override_gates
        ov_dec, ov_reason, ov_cfg = check_sport_override_gates(
            sport=sp,
            market=mkt,
            avg_score=avg_score_num,
            openai_sc=openai_sc,
            gemini_sc=gemini_sc,
            m_gap=m_gap,
            avg_gap_per_src=avg_gap_per_src,
            oriented_lm=oriented_lm,
            vol=vol_val,
        )
        if ov_dec is False:
            return False, ov_reason
        relax_keys = set(ov_cfg.get("relax_keys") or [])
        if ov_cfg.get("ai_floor") is not None:
            eff_ai_floor = float(ov_cfg["ai_floor"])
    except Exception:
        pass

    # B1: Soccer (#world-cup) rules: 25 <= Side Gap < 35 and LM < +2.0% (bypasses AI gate)
    is_soccer = sp in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sp.startswith("SOC")
    if is_soccer:
        if "soc_gap_35" not in relax_keys and mkt in ("spread", "moneyline") and m_gap >= 35.0:
            return False, f"Soccer {mkt} gap {m_gap:.1f} >= 35 (steam trap)"
        if "soc_steam_2" not in relax_keys and oriented_lm >= 2.0:
            return False, f"Soccer steam LM {oriented_lm:+.1f}% >= +2.0%"
        return True, "Soccer sweet-spot (<35 side gap, LM < +2%)"

    # B5: CBB (#cbb) -> Spread & Total only (no standalone ML);
    # - Totals with AI >= 6.50 (85.7% win rate in Nov 2026)
    # - CBB Hot-Pocket Decision Tree leaves with AI >= 6.25 (or Gemini >= 7.0 & AI >= 6.0)
    # - Standard CBB plays with AI >= 7.11 (or OpenAI+Gemini >= 6.5 & AI >= 6.80)
    is_cbb = sp in ("CBB", "NCAAB", "COLLEGE_BASKETBALL", "COLLEGE-BASKETBALL") or sp.startswith(("CBB", "NCAAB"))
    if is_cbb:
        if mkt == "moneyline":
            return False, "CBB moneyline gated to #betsy-knn (prefer spread)"
        has_cbb_dt = any(
            t.get("type") == "decision_tree"
            and (
                t.get("is_cbb_dt")
                or str(t.get("leaf_id") or "").startswith("CBB_")
                or t.get("leaf_id") == "PP_CBB_PKvsPPDog"
            )
            for t in (group or [])
        )
        og_cbb = ((openai_sc + gemini_sc) / 2.0) if (openai_sc is not None and gemini_sc is not None) else None
        if mkt == "total" and avg_score_num is not None and avg_score_num >= 6.50:
            if gemini_sc is None or gemini_sc >= 6.5 or has_cbb_dt:
                return True, f"CBB total AI {avg_score_num:.2f} >= 6.50 (Gem={gemini_sc}, DT={has_cbb_dt})"
        if has_cbb_dt and avg_score_num is not None:
            if avg_score_num >= 6.25 or (gemini_sc is not None and gemini_sc >= 7.0 and avg_score_num >= 6.0):
                return True, f"CBB Decision Tree + AI {avg_score_num:.2f} (Gem={gemini_sc})"
        if avg_score_num is not None and avg_score_num >= eff_ai_floor and (og_cbb is None or og_cbb >= 6.25):
            return True, f"CBB {mkt} AI {avg_score_num:.2f} >= {eff_ai_floor:.2f}"
        if avg_score_num is not None and avg_score_num >= 6.80 and og_cbb is not None and og_cbb >= 6.50:
            return True, f"CBB {mkt} AI {avg_score_num:.2f} >= 6.80 + OG {og_cbb:.2f} >= 6.50"
        return False, f"CBB {mkt} AI {avg_score_num} below #cbb threshold (DT={has_cbb_dt}, Gem={gemini_sc})"

    # Global A1: Require Avg(OpenAI, Gemini) >= 7.0 when both scored (prevents GPT-OSS 8.5 solo-carry)
    og_avg = None
    if openai_sc is not None and gemini_sc is not None:
        og_avg = (openai_sc + gemini_sc) / 2.0
        if "og_avg_70" not in relax_keys and og_avg < 7.0:
            return False, f"OpenAI+Gemini avg {og_avg:.2f} < 7.00 (GPT-OSS solo-carry blocked)"

    # B2: NHL (#hockey) -> Moneyline & Total only, avg_score >= 7.11
    if sp in ("NHL", "HOCKEY") or sp.startswith("NHL"):
        if "nhl_spread" not in relax_keys and mkt not in ("moneyline", "total"):
            return False, f"NHL {mkt} (puckline/TT) gated to #betsy-knn"
        if avg_score_num is not None and avg_score_num >= eff_ai_floor:
            return True, f"NHL {mkt} AI {avg_score_num:.2f} >= {eff_ai_floor:.2f}"
        return False, f"NHL AI score {avg_score_num} < {eff_ai_floor:.2f}"

    # B3: NFL (#nfl) -> Spread, Total, Team Total (no standalone ML); AI >= 7.11 or (OG >= 7.0 & AvgGap/Src >= 20)
    if sp in ("NFL", "FOOTBALL") or sp.startswith("NFL"):
        if "nfl_moneyline" not in relax_keys and mkt == "moneyline":
            return False, "NFL moneyline gated to #betsy-knn (prefer spread)"
        if avg_score_num is not None and avg_score_num >= eff_ai_floor:
            return True, f"NFL {mkt} AI {avg_score_num:.2f} >= {eff_ai_floor:.2f}"
        if avg_gap_per_src >= 20.0 and og_avg is not None and og_avg >= 7.0:
            return True, f"NFL {mkt} OpenAI+Gemini {og_avg:.2f} >= 7.0 + AvgGap/Src {avg_gap_per_src:.1f} >= 20"
        return False, f"NFL AI score {avg_score_num} < {eff_ai_floor:.2f} (AvgGap/Src {avg_gap_per_src:.1f})"

    # B4: CFB (#cfb) -> Spread & Total only, oriented_lm >= 0.0% (no RLM < 0%), AI >= 7.11
    if sp in ("CFB", "NCAAF", "NCAAFB") or sp.startswith("CFB") or sp.startswith("NCAAF"):
        if mkt not in ("spread", "total"):
            return False, f"CFB {mkt} gated to #betsy-knn"
        if "cfb_neg_rlm" not in relax_keys and oriented_lm < 0.0:
            return False, f"CFB negative RLM ({oriented_lm:+.1f}% < 0%) gated to #betsy-knn"
        if avg_score_num is not None and avg_score_num >= eff_ai_floor:
            return True, f"CFB {mkt} AI {avg_score_num:.2f} >= {eff_ai_floor:.2f} & LM {oriented_lm:+.1f}% >= 0%"
        return False, f"CFB AI score {avg_score_num} < {eff_ai_floor:.2f}"

    # B4: NBA (#nba) -> AI >= 7.11 and (Gemini >= 7.5 or AvgGap/Src >= 20)
    if sp in ("NBA", "BASKETBALL") or sp.startswith("NBA"):
        if avg_score_num is None or avg_score_num < eff_ai_floor:
            return False, f"NBA AI score {avg_score_num} < {eff_ai_floor:.2f}"
        if "nba_gem_75" in relax_keys or (gemini_sc is not None and gemini_sc >= 7.5) or avg_gap_per_src >= 20.0 or gemini_sc is None:
            return True, f"NBA AI {avg_score_num:.2f} >= {eff_ai_floor:.2f} (Gem={gemini_sc}, AvgGap/Src={avg_gap_per_src:.1f})"
        return False, f"NBA low-gap ({avg_gap_per_src:.1f} < 20) with Gemini {gemini_sc:.1f} < 7.5 gated to #betsy-knn"

    # Default for all other sports (MLB, TEN, WNBA, CBB, UFC, etc.)
    if avg_score_num is not None and avg_score_num >= eff_ai_floor:
        return True, f"{sp} AI {avg_score_num:.2f} >= {eff_ai_floor:.2f}"
    return False, f"{sp} AI score {avg_score_num} < {eff_ai_floor:.2f}"


def format_alert_pick_instruction(market_key, pick_side, home_team, away_team, markets=None, raw_game=None, sport_prefix=""):
    """
    Builds the pick instruction including spread, moneyline, or total line with proper road-team sign flipping and sport units.
    Examples:
      - Total: "Take OVER 1.5 Rounds in Sean Woodson vs Jack Jenkins"
      - Spread: "Take CIN (+1.5 Points) against SFO"
      - Moneyline: "Take CIN (+115) ML against SFO"
    """
    sport_upper = (sport_prefix or "").upper()
    if sport_upper in ("TEN", "TENNIS", "ATP", "WTA") or sport_upper.startswith("TEN"):
        unit = "Games"
    elif sport_upper in ("UFC", "MMA", "BOX", "BOXING") or sport_upper.startswith("UFC") or sport_upper.startswith("BOX"):
        unit = "Rounds"
    elif sport_upper in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_upper.startswith("SOC") or sport_upper in ("NHL", "HOCKEY") or sport_upper.startswith("NHL"):
        unit = "Goals"
    elif sport_upper in ("MLB", "BASEBALL") or sport_upper.startswith("MLB"):
        unit = "Runs"
    else:
        unit = "Points"

    matchup_str = f"{away_team} vs {home_team}"

    market_obj = (markets or {}).get(market_key) or {}
    raw_line = market_obj.get("line")
    if raw_line is None and raw_game:
        if market_key == "spread":
            raw_line = raw_game.get("close_spread_pk") or raw_game.get("line_spread_dk") or raw_game.get("close")
        elif market_key == "moneyline":
            raw_line = raw_game.get("close_ml_pk") or raw_game.get("line_moneyline_dk") or raw_game.get("close_ml")
        elif market_key == "total":
            raw_line = raw_game.get("close_total_pk") or raw_game.get("line_total_dk") or raw_game.get("close_t") or raw_game.get("total")

    if market_key in ("team_total", "tt"):
        side_lower = (pick_side or "").lower()
        if "home" in side_lower or pick_side == "home":
            target_team = home_team
            vs_team = away_team
            is_home = True
        elif "away" in side_lower or pick_side == "away":
            target_team = away_team
            vs_team = home_team
            is_home = False
        else:
            target_team = home_team
            vs_team = away_team
            is_home = True

        rec_dir = "OVER" if "over" in side_lower else ("UNDER" if "under" in side_lower else "OVER")

        tot_m = (markets or {}).get("total") or {}
        spd_m = (markets or {}).get("spread") or {}

        tot_val = tot_m.get("line")
        if tot_val is None and raw_game:
            tot_val = raw_game.get("close_total_pk") or raw_game.get("line_total_dk") or raw_game.get("close_t") or raw_game.get("total")

        spd_val = spd_m.get("line")
        if spd_val is None and raw_game:
            spd_val = raw_game.get("close_spread_pk") or raw_game.get("line_spread_dk") or raw_game.get("close")

        tot_num = None
        if tot_val is not None:
            try:
                tot_num = float(tot_val)
            except (ValueError, TypeError):
                pass

        spd_num = 0.0
        if spd_val is not None:
            try:
                spd_num = float(spd_val)
            except (ValueError, TypeError):
                pass

        tt_line_str = ""
        if tot_num is not None and tot_num > 0:
            implied_home_tt = (tot_num - spd_num) / 2.0
            implied_away_tt = (tot_num + spd_num) / 2.0
            target_tt = implied_home_tt if is_home else implied_away_tt
            rounded_tt = math.floor(target_tt * 2.0 + 0.5) / 2.0
            if rounded_tt > 0:
                tt_line_str = f" {rounded_tt:g}"

        return f"Take {target_team} {rec_dir}{tt_line_str} Team Total {unit} against"

    if market_key == "total":
        pick_str = (pick_side or "over").upper()
        if pick_str not in ("OVER", "UNDER"):
            pick_str = "OVER" if "over" in str(pick_side).lower() else "UNDER"

        line_str = ""
        if raw_line is not None and str(raw_line).strip() not in ("", "None", "nan"):
            try:
                fval = float(raw_line)
                line_str = f"{fval:g}"
            except (ValueError, TypeError):
                line_str = str(raw_line).strip()

        if line_str and line_str.lower() not in ("over", "under", "total"):
            return f"Take {pick_str} {line_str} {unit} in".strip()
        else:
            return f"Take {pick_str} {unit} in".strip()

    is_home = (pick_side == "home")
    target_team = home_team if is_home else away_team

    if market_key == "spread":
        line_str = ""
        if raw_line is not None and str(raw_line).strip() not in ("", "None", "nan"):
            try:
                fval = float(raw_line)
                # Flip spread for road team
                team_spread = fval if is_home else -fval
                if team_spread > 0:
                    line_str = f"+{team_spread:g}"
                elif team_spread < 0:
                    line_str = f"{team_spread:g}"
                else:
                    line_str = "PK"
            except (ValueError, TypeError):
                line_str = str(raw_line).strip()

        if line_str and line_str != "PK":
            return f"Take {target_team} ({line_str} {unit}) against"
        elif line_str == "PK":
            return f"Take {target_team} PK against"
        return f"Take {target_team} Spread against"

    elif market_key == "moneyline":
        ml_str = ""
        if raw_line is not None and str(raw_line).strip() not in ("", "None", "nan"):
            try:
                fval = float(raw_line)
                is_soccer = sport_upper in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_upper.startswith("SOC")
                if is_home:
                    team_ml = fval
                else:
                    if is_soccer:
                        team_ml = impute_three_way_soccer_moneyline(fval)
                    else:
                        team_ml = -fval
                if team_ml > 0:
                    ml_str = f"+{int(round(team_ml))}"
                elif team_ml < 0:
                    ml_str = f"{int(round(team_ml))}"
            except (ValueError, TypeError):
                ml_str = str(raw_line).strip()

        if ml_str:
            return f"Take {target_team} ({ml_str}) ML against"
        return f"Take {target_team} ML against"

    return f"Take {target_team} against"


def sport_channel_for(sport_prefix, default="ai-service-plays"):
    """Maps a board sport prefix to its Slack sport channel (e.g. NFL -> nfl)."""
    sp = (sport_prefix or "").upper()
    if sp in ("MLB", "BASEBALL") or sp.startswith("MLB"):
        return "mlb"
    if sp in ("TEN", "TENNIS", "ATP", "WTA") or sp.startswith("TEN"):
        return "tennis"
    if sp in ("CFB", "NCAAF", "NCAAFB") or sp.startswith("CFB") or sp.startswith("NCAAF"):
        return "cfb"
    if sp in ("NFL", "FOOTBALL") or sp.startswith("NFL"):
        return "nfl"
    if sp in ("NHL", "HOCKEY") or sp.startswith("NHL"):
        return "hockey"
    if sp in ("WNBA", "WNB") or sp.startswith("WNB"):
        return "wnba"
    if sp in ("NBA", "BASKETBALL") or sp.startswith("NBA"):
        return "nba"
    if sp in ("EUR", "EURO", "EUROLEAGUE") or sp.startswith("EUR"):
        return "euro"
    if sp in ("CBB", "NCAAB", "COLLEGE_BASKETBALL", "COLLEGE-BASKETBALL") or sp.startswith("CBB") or sp.startswith("NCAAB"):
        return "cbb"
    if sp in ("UFC", "MMA", "BOX", "BOXING") or sp.startswith("UFC") or sp.startswith("BOX"):
        return "ufc"
    if sp in ("CBA", "CBASE", "COLLEGE_BASEBALL", "COLLEGE-BASEBALL") or sp.startswith("CBA"):
        return "cbase"
    if sp in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sp.startswith("SOC"):
        return "world-cup"
    if sp in ("OLY", "OLYMPICS") or sp.startswith("OLY"):
        return "olympics"
    return default


def health_bypass_decision(group, markets):
    """
    Decides whether a grouped alert qualifies for the health decision tree AI-gate bypass.

    - H10 (10+ health gap): always bypasses (posts to the sport channel regardless of AI score).
    - Any other health leaf: bypasses only when the recommended side matches the side of the
      market's average (combined) gap. Positive gap = home lean, negative = away lean.

    Returns (qualifies: bool, reason: str). reason is "" when the group has no health play.
    """
    health_trigs = [t for t in group if t.get("type") == "decision_tree" and t.get("is_health")]
    if not health_trigs:
        return False, ""

    if any(t.get("leaf_id") == "H10" for t in health_trigs):
        return True, "H10 10+ health gap (always posts)"

    trig = health_trigs[0]
    m_key = trig.get("market_key")
    pick = (trig.get("pick_key") or "").lower()
    if pick not in ("home", "away"):
        return False, f"health pick '{pick}' is not a side pick"

    m_gap = ((markets or {}).get(m_key) or {}).get("combined_gap")
    if m_gap is None and m_key in ("spread", "moneyline"):
        sp_gap = ((markets or {}).get("spread") or {}).get("combined_gap")
        ml_gap = ((markets or {}).get("moneyline") or {}).get("combined_gap")
        if sp_gap is not None or ml_gap is not None:
            m_gap = (sp_gap or 0) + (ml_gap or 0)
    try:
        m_gap = float(m_gap) if m_gap is not None else None
    except (TypeError, ValueError):
        m_gap = None
    if m_gap is None or m_gap == 0:
        return False, f"no average gap available on {m_key} to confirm side"

    gap_side = "home" if m_gap > 0 else "away"
    leaf = trig.get("leaf_id")
    if gap_side == pick:
        return True, f"{leaf} pick {pick} matches average gap side ({m_key} gap {m_gap:+g})"
    return False, f"{leaf} pick {pick} is opposite the average gap side {gap_side} ({m_key} gap {m_gap:+g})"


def check_and_send_alerts(dry_run=False, channel="ai-service-plays"):
    lock_fd = None
    if not dry_run:
        try:
            import fcntl
            lock_fd = open("/tmp/betsy_check_starting_soon_alerts.lock", "w")
            os.set_inheritable(lock_fd.fileno(), False)
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_fd.write(str(os.getpid()))
            lock_fd.flush()
        except BlockingIOError:
            print("Another check_starting_soon_alerts.py process is already running; exiting.")
            if lock_fd:
                lock_fd.close()
            return
        except Exception as lock_exc:
            print(f"Warning: Could not acquire singleton lock: {lock_exc}")

    sent_state = load_sent_state()
    now = timezone.now()

    # Query upcoming non-final games starting in the next 45 minutes, plus delayed
    # games on today's slate whose scheduled time passed (up to 3h ago) while still notstarted/upcoming.
    sql = """
        SELECT d.* FROM sports.data d
        WHERE d.is_final = False
          AND (
            (d.date > NOW() - INTERVAL '2 minutes' AND d.date <= NOW() + INTERVAL '45 minutes')
            OR (
              d.date::date = CURRENT_DATE
              AND d.date > NOW() - INTERVAL '3 hours'
              AND d.date <= NOW() - INTERVAL '2 minutes'
              AND LOWER(COALESCE(d.status, '')) IN ('notstarted', 'upcoming')
              AND d.away_score IS NULL
              AND d.home_score IS NULL
              AND UPPER(LEFT(d.sport, 3)) != 'SOC'
            )
          )
        ORDER BY d.date ASC;
    """

    with connection.cursor() as cur:
        cur.execute(sql)
        desc = cur.description
        cols = [c[0] for c in desc]
        raw_db_rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    if not raw_db_rows:
        print("No upcoming non-final games starting within < 45 minutes.")
        return

    board_rows = [normalize_board_row(r) for r in raw_db_rows]
    raw_by_id = {r["id"]: r for r in raw_db_rows}

    # Join VSiN picks table and attach picks, health grades & Pre-AI [B] composite scores
    attach_vsin_picks(board_rows)
    attach_health_grades(board_rows)
    attach_composite_scores(board_rows)

    print(f"Evaluating {len(board_rows)} raw games starting within 45 minutes...")

    state_changed = False

    for r in board_rows:
        game_id = r.get("id")
        sport_prefix = (r.get("sport_prefix") or "SPORTS").upper()
        raw_game = raw_by_id.get(game_id) or {}

        # Filter 1: Ignore Boxing/Combat/CBASE
        if sport_prefix in EXCLUDED_SPORTS:
            print(f"Skipping game {game_id} ({r.get('away_team')} @ {r.get('home_team')}): Sport '{sport_prefix}' is excluded.")
            continue

        is_soccer = sport_prefix in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_prefix.startswith("SOC")
        is_tennis = sport_prefix in ("TEN", "TENNIS", "ATP", "WTA") or sport_prefix.startswith("TEN")
        is_euro = sport_prefix in ("EUR", "EURO", "EUROLEAGUE") or sport_prefix.startswith("EUR")
        is_cbb = sport_prefix in ("CBB", "NCAAB", "COLLEGE_BASKETBALL", "COLLEGE-BASKETBALL") or sport_prefix.startswith(("CBB", "NCAAB"))
        has_health_edge = (r.get("health_diff") is not None and abs(float(r["health_diff"])) >= 5.0)
        g_date = raw_game.get("date")
        is_nba_pre = (sport_prefix == "NBA" and (is_nba_preseason_game(g_date) or bool(r.get("is_nba_preseason") or raw_game.get("is_nba_preseason"))))

        # Pre-evaluate Decision Tree leaves and Pre-AI [B] Composite Score threshold plays
        # so qualifying plays always enter the AI pipeline even if Pikkit volume is still building.
        dt_eval = evaluate_decision_tree_game(r, ruleset="default", min_sources=1 if is_euro else 2)
        has_cbb_dt_edge = is_cbb and any(
            p.get("is_cbb_dt") or p.get("leaf_id") == "PP_CBB_PKvsPPDog"
            for p in dt_eval.get("plays", [])
        )
        composite_plays = evaluate_composite_threshold_plays(r, min_sources=2)
        has_composite_edge = bool(composite_plays)

        # Filter 2: Must have Pikkit data (exempt for Soccer, EuroLeague, Health Edge, CBB DT Hot-Pocket, and Composite Score Threshold)
        has_pikkit = bool(raw_game.get("pk_id") or raw_game.get("tickets_pk") or raw_game.get("total_wagered_pk"))
        if not has_pikkit and not is_soccer and not is_euro and not has_health_edge and not has_cbb_dt_edge and not has_composite_edge:
            print(f"Skipping game {game_id} ({r.get('away_team')} @ {r.get('home_team')}): Missing Pikkit data.")
            continue

        # Filter 3: Minimum Volume ($30K default, $15K for Tennis; exempt for Soccer, EuroLeague, Health Edge, NBA Preseason DT, CBB DT Hot-Pocket, and Composite Score Threshold)
        raw_vol = float(raw_game.get("wager_sum") or 0.0)
        pk_vol = float(raw_game.get("total_wagered_pk") or 0.0)
        wager_volume = max(raw_vol, pk_vol)
        min_vol_threshold = TENNIS_MIN_VOLUME_THRESHOLD if is_tennis else MIN_VOLUME_THRESHOLD
        if not is_soccer and not is_euro and not has_health_edge and not is_nba_pre and not has_cbb_dt_edge and not has_composite_edge and wager_volume < min_vol_threshold:
            print(f"Skipping game {game_id} ({r.get('away_team')} @ {r.get('home_team')}): Volume ${wager_volume:,.0f} < ${min_vol_threshold:,.0f}.")
            continue

        standard_vol_ok = is_soccer or is_euro or (has_pikkit and wager_volume >= min_vol_threshold)

        # Filter 4: Reject unconfirmed 00:00:00 placeholder start times
        if g_date and hasattr(g_date, "time") and g_date.time().hour == 0 and g_date.time().minute == 0:
            if not raw_game.get("start_time_confirmed"):
                print(f"Skipping game {game_id} ({r.get('away_team')} @ {r.get('home_team')}): Unconfirmed 00:00:00 placeholder start time.")
                continue

        away = r.get("away_team", "Away")
        home = r.get("home_team", "Home")
        rot = r.get("rot") or ""
        time_lbl = r.get("time_label") or "Soon"

        # Format attached VSiN picks & props if any exist
        vsin_picks = r.get("vsin_picks") or []
        vsin_str = ""
        if vsin_picks:
            items = []
            for p in vsin_picks:
                if not p.get("text"):
                    continue
                prop_tag = " [Prop]" if p.get("is_prop") else ""
                items.append(f"{p['expert']}: {p['text']}{prop_tag}")
            vsin_str = "vsin: " + " | ".join(items)

        markets = {m["key"]: m for m in r.get("markets", [])}
        spread_m = markets.get("spread")
        ml_m = markets.get("moneyline")
        total_m = markets.get("total")

        sp_src = spread_m.get("source_count", 0) if spread_m else 0
        ml_src = ml_m.get("source_count", 0) if ml_m else 0
        tot_src = total_m.get("source_count", 0) if total_m else 0

        raw_sp_gap = spread_m.get("combined_gap") if spread_m else None
        ml_gap = ml_m.get("combined_gap") if (ml_m and ml_src >= 2) else None
        if spread_m and sp_src >= 2:
            sp_gap = raw_sp_gap
        elif is_tennis and spread_m and sp_src >= 1 and ml_gap is not None and raw_sp_gap is not None and (raw_sp_gap * ml_gap > 0):
            # Include 1-source Pikkit Tennis spread gap when aligned with 2-source Moneyline gap
            sp_gap = raw_sp_gap
        else:
            sp_gap = None

        raw_tot_gap = total_m.get("combined_gap") if total_m else None
        if total_m and tot_src >= 2:
            tot_gap = raw_tot_gap
        elif is_tennis and total_m and tot_src >= 1 and raw_tot_gap is not None and abs(raw_tot_gap) >= 25.0:
            # Allow 1-source Pikkit Tennis Total when gap >= 25.0 (DK rarely posts Tennis Total splits)
            tot_gap = raw_tot_gap
        else:
            tot_gap = None

        side_sources = max(sp_src, ml_src)
        total_sources = tot_src
        tt_sources = max(sp_src, ml_src, tot_src)

        combined_side_gap = (sp_gap or 0) + (ml_gap or 0) if (sp_gap is not None or ml_gap is not None) else None
        side_avg = abs(combined_side_gap) / side_sources if (combined_side_gap is not None and side_sources >= 2) else 0.0

        tot_avg = abs(tot_gap) / total_sources if (tot_gap is not None and (total_sources >= 2 or (is_tennis and total_sources >= 1))) else 0.0

        combined_tt_gap = (abs(combined_side_gap or 0) + abs(tot_gap or 0)) if (combined_side_gap is not None or tot_gap is not None) else 0.0
        tt_avg = combined_tt_gap / tt_sources if tt_sources >= 2 else 0.0

        # Check threshold criteria (all require min_sources >= 2)
        triggers = []

        # 0. 🌳 DECISION TREE ALERT! (Generalized Leaves 19 & 21, Tennis Rules, EuroLeague Rules, and CBB Hot-Pockets)
        if dt_eval.get("qualifies"):
            for play in dt_eval.get("plays", []):
                p_mkey = play.get("market_key")
                p_pick = play.get("recommended_pick")
                p_lid = play.get("leaf_id")
                p_badge = play.get("badge_text") or f"Decision Tree (Leaf {p_lid})"
                is_tennis_play = play.get("is_tennis_dt", False)
                is_health_play = play.get("leaf_type") == "health"
                is_nba_pre_play = play.get("is_nba_pre_dt", False)
                is_euro_play = play.get("is_euro_dt", False)
                is_pp_play = play.get("is_pp_dt", False)
                is_cbb_play = play.get("is_cbb_dt", False) or (is_cbb and p_lid == "PP_CBB_PKvsPPDog")

                # Sport-specific side market optimization:
                # - NHL: Prefer Moneyline over ±1.5 puckline spread
                # - NFL / CFB / CBB: Prefer Spread over Moneyline
                if sport_prefix in ("NHL", "HOCKEY") and p_mkey == "spread" and ml_m:
                    p_mkey = "moneyline"
                elif sport_prefix in ("NFL", "CFB", "NCAAF", "CBB", "NCAAB") and p_mkey == "moneyline" and spread_m:
                    p_mkey = "spread"

                if is_health_play and p_lid == "H10":
                    prefix_str = "🌳 🏥 10+ HEALTH GAP ALERT!:"
                elif is_health_play:
                    prefix_str = "🌳 🏥 HEALTH DECISION TREE ALERT!:"
                elif is_tennis_play:
                    prefix_str = "🌳 🎾 DECISION TREE ALERT!:"
                elif is_nba_pre_play:
                    prefix_str = "🌳 🏀 NBA PRESEASON ALERT!:"
                elif is_euro_play:
                    prefix_str = "🌳 🏀 DECISION TREE ALERT!:"
                elif is_cbb_play:
                    prefix_str = "🌳 🏀 CBB DECISION TREE ALERT!:"
                elif is_pp_play:
                    prefix_str = "🌳 🎯 DECISION TREE ALERT!:"
                else:
                    prefix_str = "🌳 DECISION TREE ALERT!:"
                
                m_obj = markets.get(p_mkey) or {}
                m_gap = m_obj.get("combined_gap")
                gap_mag = abs(m_gap) if m_gap is not None else 0.0
                
                instruction_str = format_alert_pick_instruction(p_mkey, p_pick, home, away, markets=markets, raw_game=raw_game, sport_prefix=sport_prefix)

                if is_tennis_play:
                    detail_str = f"<https://gpt-bet.com/betsy/decision-tree/glossary#tennis-decision-tree|{p_badge}>"
                elif is_nba_pre_play:
                    detail_str = f"<https://gpt-bet.com/betsy/decision-tree/glossary#nba-preseason-decision-tree|{p_badge}>"
                elif is_euro_play:
                    detail_str = f"<https://gpt-bet.com/betsy/decision-tree/glossary#euro-decision-tree|{p_badge}>"
                elif is_pp_play:
                    detail_str = f"<https://gpt-bet.com/betsy/decision-tree/glossary#playerprops-decision-tree|{p_badge}>"
                else:
                    detail_str = f"<https://gpt-bet.com/betsy/decision-tree/glossary#decision-trees|{p_badge}>"

                triggers.append({
                    "type": "decision_tree",
                    "prefix": prefix_str,
                    "key": f"{game_id}_dt_{p_mkey}_{p_pick}_{p_lid}",
                    "market_key": p_mkey,
                    "pick_key": p_pick,
                    "instruction": instruction_str,
                    "detail": detail_str,
                    "leaf_id": p_lid,
                    "is_health": is_health_play,
                    "is_cbb_dt": is_cbb_play,
                })

        # 0B. ⭐ BETSY COMPOSITE SCORE [B] THRESHOLD ALERT! (Pre-AI [B] >= Sport/Market Floor, min 2 sources)
        for cp in composite_plays:
            cp_mkey = cp["market_key"]
            cp_pick = cp["recommended_pick"]
            cp_pre_ai = int(cp["pre_ai_score"])
            cp_thresh = int(cp["threshold"])
            cp_win_pct = cp.get("win_pct") or ""
            cp_src = int(cp.get("source_count") or 0)

            # Sport-specific side market optimization (matches Decision Tree & ML>=74 routing):
            # - NHL: Prefer Moneyline over ±1.5 puckline spread
            # - NFL / CFB / CBB: Prefer Spread over Moneyline
            trig_mkey = cp_mkey
            if sport_prefix in ("NHL", "HOCKEY") and trig_mkey == "spread" and ml_m:
                trig_mkey = "moneyline"
            elif sport_prefix in ("NFL", "CFB", "NCAAF", "CBB", "NCAAB") and trig_mkey == "moneyline" and spread_m:
                trig_mkey = "spread"

            instruction_str = format_alert_pick_instruction(
                trig_mkey, cp_pick, home, away,
                markets=markets, raw_game=raw_game, sport_prefix=sport_prefix,
            )
            comp_lm_lbl = format_alert_lm_rlm_label(raw_game, trig_mkey, cp_pick, markets=markets)
            routed_note = f" (via {cp_mkey.upper()})" if trig_mkey != cp_mkey else ""
            home_only_note = " [🏠 Home-Only]" if cp.get("is_home_only") else ""
            lm_suffix = f" • {comp_lm_lbl}" if comp_lm_lbl else ""
            win_pct_suffix = f" ({cp_win_pct})" if cp_win_pct else ""
            detail_str = (
                f"<https://gpt-bet.com/betsy/decision-tree/glossary#board-legend|"
                f"Composite [B {cp_pre_ai}] ≥ {cp_thresh} {sport_prefix} Floor{win_pct_suffix}>"
                f"{routed_note} ({cp_src} sources{home_only_note}){lm_suffix}"
            )
            triggers.append({
                "type": f"composite_{trig_mkey}",
                "prefix": "⭐ COMPOSITE SCORE ALERT!:",
                "key": f"{game_id}_comp_{trig_mkey}_{cp_pick}",
                "market_key": trig_mkey,
                "pick_key": cp_pick,
                "instruction": instruction_str,
                "detail": detail_str,
                "composite_score": cp_pre_ai,
                "composite_threshold": cp_thresh,
                "is_composite": True,
            })

        # Soccer Moneyline Sweet-Spot: 25 <= Gap < 35 and LM < +2.0% (min 1 source)
        if is_soccer and ml_m:
            soc_ml_gap = ml_m.get("combined_gap")
            if soc_ml_gap is not None and 25 <= abs(soc_ml_gap) < 35:
                target_side = "home" if soc_ml_gap > 0 else "away"
                soc_lm, _ = compute_oriented_lm_pct(raw_game, "moneyline", target_side)
                if soc_lm < 2.0:
                    instruction_str = format_alert_pick_instruction(
                        "moneyline", target_side, home, away,
                        markets=markets, raw_game=raw_game, sport_prefix=sport_prefix
                    )
                    soc_src = ml_m.get("source_count", 1)
                    triggers.append({
                        "type": "soccer_ml_25",
                        "prefix": "⚽ SOCCER ML ALERT!:",
                        "key": f"{game_id}_soc_ml_{target_side}_25",
                        "market_key": "moneyline",
                        "pick_key": target_side,
                        "instruction": instruction_str,
                        "detail": f"Soccer ML Gap: {abs(soc_ml_gap):g} (25-35 sweet-spot, {soc_src} source{'s' if soc_src > 1 else ''})",
                    })

        # Soccer Spread Sweet-Spot: 25 <= Gap < 35 and LM < +2.0% (min 1 source)
        if is_soccer and spread_m:
            soc_sp_gap = spread_m.get("combined_gap")
            if soc_sp_gap is not None and 25 <= abs(soc_sp_gap) < 35:
                target_side = "home" if soc_sp_gap > 0 else "away"
                soc_lm, _ = compute_oriented_lm_pct(raw_game, "spread", target_side)
                if soc_lm < 2.0:
                    instruction_str = format_alert_pick_instruction(
                        "spread", target_side, home, away,
                        markets=markets, raw_game=raw_game, sport_prefix=sport_prefix
                    )
                    soc_src = spread_m.get("source_count", 1)
                    triggers.append({
                        "type": "soccer_spread_25",
                        "prefix": "⚽ SOCCER SPREAD ALERT!:",
                        "key": f"{game_id}_soc_sp_{target_side}_25",
                        "market_key": "spread",
                        "pick_key": target_side,
                        "instruction": instruction_str,
                        "detail": f"Soccer Spread Gap: {abs(soc_sp_gap):g} (25-35 sweet-spot, {soc_src} source{'s' if soc_src > 1 else ''})",
                    })

        # Soccer Total Gap >= 25 and LM < +2.0% (min 1 source)
        if is_soccer and total_m:
            soc_tot_gap = total_m.get("combined_gap")
            if soc_tot_gap is not None and abs(soc_tot_gap) >= 25:
                target_dir = "over" if soc_tot_gap > 0 else "under"
                soc_lm, _ = compute_oriented_lm_pct(raw_game, "total", target_dir)
                if soc_lm < 2.0:
                    instruction_str = format_alert_pick_instruction(
                        "total", target_dir, home, away,
                        markets=markets, raw_game=raw_game, sport_prefix=sport_prefix
                    )
                    soc_src = total_m.get("source_count", 1)
                    triggers.append({
                        "type": "soccer_total_25",
                        "prefix": "⚽ SOCCER TOTAL ALERT!:",
                        "key": f"{game_id}_soc_tot_{target_dir}_25",
                        "market_key": "total",
                        "pick_key": target_dir,
                        "instruction": instruction_str,
                        "detail": f"Soccer Total Gap: {abs(soc_tot_gap):g} (>=25, {soc_src} source{'s' if soc_src > 1 else ''})",
                    })

        # 1. Combined Side Gap per Source > 25.0 (> 22.0 for Tennis with aligned Spread+ML; min 2 sources; non-Soccer)
        side_threshold = 22.0 if (is_tennis and sp_gap is not None and ml_gap is not None) else 25.0
        if not is_soccer and standard_vol_ok and combined_side_gap is not None and side_sources >= 2 and side_avg > side_threshold:
            target_side = "home" if combined_side_gap > 0 else "away"
            if sport_prefix in ("NHL", "HOCKEY"):
                m_key = "moneyline" if ml_m else "spread"
            elif sport_prefix in ("NFL", "CFB", "NCAAF", "CBB", "NCAAB"):
                m_key = "spread" if spread_m else "moneyline"
            else:
                m_key = "spread" if (spread_m and sp_src >= 2) else "moneyline"
            instruction_str = format_alert_pick_instruction(m_key, target_side, home, away, markets=markets, raw_game=raw_game, sport_prefix=sport_prefix)
            side_lm_lbl = format_alert_lm_rlm_label(raw_game, m_key, target_side, markets=markets)
            sweet_lbl = " [25-40 Sweet-Spot]" if 25.0 <= abs(ml_gap or combined_side_gap) <= 40.0 else ""
            lm_suffix = f" • {side_lm_lbl}" if side_lm_lbl else ""
            triggers.append({
                "type": "side",
                "key": f"{game_id}_side_25",
                "market_key": m_key,
                "pick_key": target_side,
                "instruction": instruction_str,
                "detail": f">{side_threshold:g} Gap/Source (Combined Side Gap: {abs(combined_side_gap or 0):.1f}, {side_sources} sources{sweet_lbl}){lm_suffix}",
            })

        # 2. Total Combined Gap per Source > 17.5 (min 2 sources, or 1-source Tennis Pikkit Total >= 25.0)
        if standard_vol_ok and tot_gap is not None and (total_sources >= 2 or (is_tennis and total_sources >= 1 and tot_avg >= 25.0)) and tot_avg > 17.5:
            target_direction = "over" if tot_gap > 0 else "under"
            instruction_str = format_alert_pick_instruction("total", target_direction, home, away, markets=markets, raw_game=raw_game, sport_prefix=sport_prefix)
            tot_lm_lbl = format_alert_lm_rlm_label(raw_game, "total", target_direction, markets=markets)
            tot_sweet_lbl = " [25-40 Sweet-Spot]" if 25.0 <= abs(tot_gap) <= 40.0 else ""
            tot_lm_suffix = f" • {tot_lm_lbl}" if tot_lm_lbl else ""
            src_word = "source" if total_sources == 1 else "sources"
            triggers.append({
                "type": "total",
                "key": f"{game_id}_total_17.5",
                "market_key": "total",
                "pick_key": target_direction,
                "instruction": instruction_str,
                "detail": f">17.5 Gap/Source (Combined Total Gap: {abs(tot_gap or 0):.1f}, {total_sources} {src_word}{tot_sweet_lbl}){tot_lm_suffix}",
            })

        # 3. Combined TT Gap per Source > 35.0 (min 2 sources; restricted to NFL only per Rule A2)
        if standard_vol_ok and sport_prefix == "NFL" and combined_tt_gap > 0 and tt_sources >= 2 and tt_avg > 35.0:
            if combined_side_gap is not None and tot_gap is not None:
                if combined_side_gap < 0 and tot_gap > 0:
                    tt_pick_side = "away_over"
                elif combined_side_gap < 0 and tot_gap < 0:
                    tt_pick_side = "home_under"
                elif combined_side_gap > 0 and tot_gap > 0:
                    tt_pick_side = "home_over"
                else:
                    tt_pick_side = "away_under"
            else:
                tt_pick_side = "home_over" if (combined_side_gap or 0) > 0 else "away_over"

            rec = format_alert_pick_instruction("team_total", tt_pick_side, home, away, markets=markets, raw_game=raw_game, sport_prefix=sport_prefix)

            triggers.append({
                "type": "tt",
                "key": f"{game_id}_tt_35",
                "market_key": "team_total",
                "pick_key": tt_pick_side,
                "instruction": rec,
                "detail": f">35.0 TT Gap/Source (Combined TT Gap: {combined_tt_gap:.1f}, {tt_sources} sources)",
            })

        # 4. Individual Spread Gap >= 74 (min 2 sources; skip on Soccer and NHL puckline)
        if not is_soccer and standard_vol_ok and sport_prefix not in ("NHL", "HOCKEY") and sp_gap is not None and sp_src >= 2 and abs(sp_gap) >= 74:
            target_side = "home" if sp_gap > 0 else "away"
            instruction_str = format_alert_pick_instruction("spread", target_side, home, away, markets=markets, raw_game=raw_game, sport_prefix=sport_prefix)
            triggers.append({
                "type": "spread_74",
                "key": f"{game_id}_sp_74",
                "market_key": "spread",
                "pick_key": target_side,
                "instruction": instruction_str,
                "detail": f"Spread Gap: {abs(sp_gap):g} (>=74, {sp_src} sources)",
            })

        # 5. Individual Moneyline Gap >= 74 (min 2 sources; skip on Soccer, route NFL/CFB/CBB to spread if available)
        if not is_soccer and standard_vol_ok and ml_gap is not None and ml_src >= 2 and abs(ml_gap) >= 74:
            target_side = "home" if ml_gap > 0 else "away"
            ml_trig_mkey = "spread" if (sport_prefix in ("NFL", "CFB", "NCAAF", "CBB", "NCAAB") and spread_m) else "moneyline"
            instruction_str = format_alert_pick_instruction(ml_trig_mkey, target_side, home, away, markets=markets, raw_game=raw_game, sport_prefix=sport_prefix)
            triggers.append({
                "type": "ml_74",
                "key": f"{game_id}_ml_74",
                "market_key": ml_trig_mkey,
                "pick_key": target_side,
                "instruction": instruction_str,
                "detail": f"ML Gap: {abs(ml_gap):g} (>=74, {ml_src} sources)",
            })

        # 6. Unanimous VSiN Pick (No Opposition) + High Gap (min 2 sources)
        for m_key, m_obj in (markets.items() if standard_vol_ok else ()):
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

                qualifies = False
                if gap_mag > 50:
                    qualifies = True
                elif m_key in ("spread", "moneyline") and combined_side_gap is not None and abs(combined_side_gap) > 75:
                    qualifies = True
                elif m_key == "total" and combined_tt_gap > 75:
                    qualifies = True

                if qualifies:
                    instruction_str = format_alert_pick_instruction(m_key, v_side, home, away, markets=markets, raw_game=raw_game, sport_prefix=sport_prefix)
                    triggers.append({
                        "type": f"vsin_{m_key}",
                        "key": f"{game_id}_vsin_{m_key}_{v_side}",
                        "market_key": m_key,
                        "pick_key": v_side,
                        "instruction": f"VSiN Pick ({v_side.upper()}): {instruction_str}",
                        "detail": f"VSiN Consensus + High Gap: {gap_mag:g} (>50/75, {m_src} sources)",
                    })

        # Group triggers by pick_type ('side', 'total', 'team_total') so at most ONE alert
        # per pick type per game is evaluated and sent.
        for pick_type, market_type, pick_key, primary_trig, group, all_bucket_trigs in group_triggers_by_pick_type(triggers):
            pick_type_dedup_key = f"{game_id}_picktype_{pick_type}"
            group_dedup_key = f"{game_id}_{market_type}_{pick_key}"
            if not dry_run:
                sent_state.update(load_sent_state())
            if is_pick_type_already_sent(sent_state, game_id, pick_type, market_type=market_type, pick_key=pick_key, group=all_bucket_trigs):
                continue

            # For delayed games past their scheduled start time, re-verify live DB status/scores
            # in case background pikkit_refresh_event just marked the match inprogress.
            game_start_dt = raw_game.get("date")
            if get_seconds_to_start(game_start_dt, timezone.now()) <= 0:
                try:
                    with connection.cursor() as cur_chk:
                        cur_chk.execute(
                            "SELECT status, is_final, away_score, home_score, date FROM sports.data WHERE id = %s",
                            (game_id,),
                        )
                        chk_row = cur_chk.fetchone()
                    if chk_row:
                        chk_status, chk_final, chk_away_sc, chk_home_sc, chk_date = chk_row
                        raw_game["status"] = chk_status
                        raw_game["is_final"] = chk_final
                        raw_game["away_score"] = chk_away_sc
                        raw_game["home_score"] = chk_home_sc
                        if chk_date:
                            raw_game["date"] = chk_date
                            game_start_dt = chk_date
                        if (
                            chk_final
                            or chk_away_sc is not None
                            or chk_home_sc is not None
                            or str(chk_status or "").strip().lower() not in ("notstarted", "upcoming")
                        ):
                            print(
                                f"Skipping delayed game {game_id} ({away} @ {home}): "
                                f"live DB status is now '{chk_status}' (scores: {chk_away_sc}-{chk_home_sc})."
                            )
                            continue
                except Exception as chk_exc:
                    print(f"Warning: Could not re-check live status for delayed game {game_id}: {chk_exc}")

            # Run all models on candidate (reusing shared snapshot) & fetch AI score + clickable snapshot URL
            avg_score_str = ""
            avg_score_num = None
            super_score_str = ""
            summary_text = ""
            analysis_url = ""
            snapshot = None
            results = []
            scores = []
            selection_text = primary_trig.get("instruction")

            try:
                # Check if a recent full analysis was ALREADY completed for this game matching this pick type
                existing_snapshot = None
                existing_scores = []

                try:
                    from sports.models import GameAnalysisSnapshot
                    # 1. First check exact market/pick
                    exact_snaps = GameAnalysisSnapshot.objects.filter(
                        sports_data_id=game_id,
                        market=market_type,
                        pick=pick_key,
                    ).order_by("-created_at")

                    for snap in exact_snaps:
                        if is_recent_snapshot(snap, game_date=game_start_dt, now=now, max_age_hours=1.0):
                            existing_snapshot = snap
                            existing_scores = successful_scores(provider_results(snap))
                            break

                    # 2. If not found, check if a snapshot matching the same pick type (side, total, team total)
                    # and selection was completed within an hour of gametime
                    if not existing_snapshot:
                        all_game_snaps = GameAnalysisSnapshot.objects.filter(
                            sports_data_id=game_id
                        ).order_by("-created_at")

                        for snap in all_game_snaps:
                            if does_snapshot_match_pick(snap, market_type, pick_key):
                                if is_recent_snapshot(snap, game_date=game_start_dt, now=now, max_age_hours=1.0):
                                    existing_snapshot = snap
                                    existing_scores = successful_scores(provider_results(snap))
                                    break
                except Exception as snap_lookup_err:
                    print(f"Warning: Error querying existing snapshots for game {game_id}: {snap_lookup_err}")

                if existing_snapshot:
                    print(f"Re-using recent handicap snapshot {existing_snapshot.pk} for game {game_id} ({existing_snapshot.market} {existing_snapshot.pick})...")
                    snapshot = existing_snapshot
                else:
                    if market_type and pick_key and game_id:
                        print(f"Redoing analysis for game {game_id} ({market_type} {pick_key})...")
                        try:
                            snapshot = create_snapshot(
                                sports_data_id=game_id,
                                market=market_type,
                                pick=pick_key,
                                requested_by=None,
                            )
                        except Exception as create_exc:
                            print(f"Note: create_snapshot failed ({create_exc}), falling back to get_or_create_shared_snapshot")
                            snapshot, _ = get_or_create_shared_snapshot(
                                sports_data_id=game_id,
                                market=market_type,
                                pick=pick_key,
                                requested_by=None,
                            )

                if snapshot:
                    analysis_url = f"https://gpt-bet.com/betsy/analysis/{snapshot.pk}"
                    attempts = latest_attempts(snapshot)
                    for provider in PROVIDER_ORDER:
                        if provider == "grok" and is_grok_disabled():
                            continue
                        if provider not in attempts:
                            create_attempt(snapshot, provider)
                    attempts = latest_attempts(snapshot)
                    runnable_ids = [
                        attempt.pk for attempt in attempts.values()
                        if attempt.status == ModelAnalysisAttempt.STATUS_PENDING
                    ]

                    # Launch pending attempts in the background
                    if runnable_ids and not dry_run:
                        launch_attempts(runnable_ids)

                    # Calculate how long we can afford to wait before game kickoff.
                    # Wait specifically for the 3 main models (OpenAI, Gemini, GPT-OSS).
                    KICKOFF_BUFFER_SECONDS = 35.0
                    MAX_WAIT_SECONDS = 90.0
                    now_check = timezone.now()
                    rem_sec = get_seconds_to_start(game_start_dt, now_check)
                    is_delayed_unstarted = (
                        rem_sec <= KICKOFF_BUFFER_SECONDS
                        and str(raw_game.get("status") or "").strip().lower() in ("notstarted", "upcoming")
                        and raw_game.get("away_score") is None
                        and raw_game.get("home_score") is None
                    )
                    if is_delayed_unstarted:
                        allowed_wait = MAX_WAIT_SECONDS
                    else:
                        allowed_wait = min(MAX_WAIT_SECONDS, max(0.0, rem_sec - KICKOFF_BUFFER_SECONDS))

                    # Check if any of the 3 main models are currently pending or running
                    pending_main = ModelAnalysisAttempt.objects.filter(
                        snapshot=snapshot,
                        provider__in=MAIN_PROVIDERS,
                        status__in=[ModelAnalysisAttempt.STATUS_PENDING, ModelAnalysisAttempt.STATUS_RUNNING]
                    ).count()

                    if pending_main > 0 and allowed_wait > 0.0 and not dry_run:
                        print(f"Waiting for 3 main models on game {game_id} ({market_type} {pick_key}) with max wait {allowed_wait:.1f}s (kickoff in {rem_sec:.1f}s)...")
                        deadline = time.time() + allowed_wait
                        while time.time() < deadline:
                            time.sleep(1.0)
                            pending_main = ModelAnalysisAttempt.objects.filter(
                                snapshot=snapshot,
                                provider__in=MAIN_PROVIDERS,
                                status__in=[ModelAnalysisAttempt.STATUS_PENDING, ModelAnalysisAttempt.STATUS_RUNNING]
                            ).count()
                            if pending_main == 0:
                                break

                    # Fetch model results and average score
                    results = provider_results(snapshot)
                    scores = successful_scores(results)
                    if scores:
                        avg_val = sum(scores) / len(scores)
                        avg_score_num = avg_val
                        avg_score_str = f"{avg_val:.1f}/10"

                    # Refresh snapshot from DB to get the latest ai_summary (auto-generated upon attempt completion)
                    try:
                        snapshot.refresh_from_db()
                    except Exception:
                        pass

                    summary_text = getattr(snapshot, "ai_summary", "") or ""

                    # If summary is missing or ongoing, try to synthesize it now if main models are done
                    pending_main_now = ModelAnalysisAttempt.objects.filter(
                        snapshot=snapshot,
                        provider__in=MAIN_PROVIDERS,
                        status__in=[ModelAnalysisAttempt.STATUS_PENDING, ModelAnalysisAttempt.STATUS_RUNNING]
                    ).count()
                    if (not summary_text or "analysis is ongoing" in summary_text.lower()) and not dry_run:
                        if (pending_main_now == 0 and scores) or len(scores) >= 2:
                            try:
                                summary_text = generate_and_save_ai_summary(snapshot) or ""
                            except Exception as sum_exc:
                                print(f"Warning: AI summary generation failed: {sum_exc}")

                    # Super score (Claude Fable / Grok) if available
                    if scores:
                        super_val = getattr(snapshot, "super_grok_fable_avg_score", None)
                        if super_val is None:
                            try:
                                from sports.analysis import super_grok_fable_average_score
                                super_val = super_grok_fable_average_score(snapshot)
                            except Exception:
                                super_val = None
                        if super_val is not None:
                            super_score_str = f"{super_val:.1f}/10"
            except Exception as exc:
                print(f"Warning: Model analysis execution failed for game {game_id}: {exc}")

            # 18-minute kickoff cutoff vs 3 main models summary completion guard:
            # Because vsin-cron runs on 15-minute slots (+ 1-5m jitter), deferring when <= 18m
            # to kickoff risks the next pass running after kickoff. Also proceed if >= 2 main models
            # have completed with a valid summary after waiting MAX_WAIT_SECONDS.
            summary_is_complete = is_three_models_summary_complete(snapshot, summary_text)
            two_models_ready = (
                len(scores) >= 2
                and bool(summary_text)
                and "analysis is ongoing" not in summary_text.lower()
            )
            now_check = timezone.now()
            rem_sec = get_seconds_to_start(game_start_dt, now_check)
            MINUTES_TO_KICKOFF_THRESHOLD = 1080.0  # 18 minutes (covers 15m cron interval + jitter)

            if not summary_is_complete and not two_models_ready:
                if rem_sec > MINUTES_TO_KICKOFF_THRESHOLD:
                    prefix = "[DRY RUN] " if dry_run else ""
                    print(
                        f"⏳ {prefix}Deferring alert for {away} @ {home} ({primary_trig['instruction']}): "
                        f"3 main models summary is not complete yet and game is {rem_sec/60:.1f}m away (> 18m). "
                        f"Will post on next pass once complete."
                    )
                    continue  # Do not post to Slack, do not update sent_state!
                else:
                    # Within 18 minutes to kickoff: post alert now so user does not miss kickoff on next 15m cron slot
                    print(
                        f"⚠️ Within 18 minutes to kickoff ({rem_sec/60:.1f}m <= 18m) for {away} @ {home}. "
                        f"Posting alert now even though 3 main models summary is incomplete."
                    )
                    if not summary_text or "analysis is ongoing" in summary_text.lower():
                        summary_text = "• Analysis is currently ongoing. Click the link below to wait for it if you want."

            # Calculate cash and ticket averages based on trigger market scope
            trig_type = primary_trig.get("type", "")
            m_key = primary_trig.get("market_key", "")

            avg_cash_str = ""
            avg_tickets_str = ""
            avg_cash_side = ""
            avg_tix_side = ""
            avg_cash_tot = ""
            avg_tix_tot = ""

            if trig_type == "tt":
                avg_cash_side, avg_tix_side = get_market_averages(r, ["spread", "moneyline"])
                avg_cash_tot, avg_tix_tot = get_market_averages(r, ["total"])
            elif trig_type == "side":
                avg_cash_str, avg_tickets_str = get_market_averages(r, ["spread", "moneyline"])
            elif trig_type in ("total", "spread_74", "ml_74", "soccer_spread_25", "soccer_total_25", "soccer_ml_25") or trig_type.startswith(("vsin_", "composite_")):
                avg_cash_str, avg_tickets_str = get_market_averages(r, [m_key])
            else:
                avg_cash_str, avg_tickets_str = get_market_averages(r, [m_key] if m_key else ["spread", "moneyline", "total"])

            pk_move_val = format_alert_lm_rlm_label(raw_game, market_type, pick_key, markets=markets)

            alert_prefix = primary_trig.get("prefix") or "30 MIN WARNING:"
            rot_str = f"rotation number: {rot}" if rot else ""
            vol_str = f"volume: ${wager_volume:,.0f}" if wager_volume > 0 else ""

            # Combine details across all matched triggers for this pick
            combined_details = []
            for t in [primary_trig] + [t for t in group if t is not primary_trig]:
                d = t.get("detail", "").strip()
                if d and d not in combined_details:
                    combined_details.append(d)
            detail_str = " • ".join(combined_details) if combined_details else primary_trig.get("detail", "")

            msg_parts = [
                f"{alert_prefix} {time_lbl} {sport_prefix} {primary_trig['instruction']} {rot_str}",
                f"threshold: {detail_str}",
                f"matchup: {away} @ {home}",
            ]
            if vol_str:
                msg_parts.append(vol_str)
            if pk_move_val:
                msg_parts.append(f"pk_move: {pk_move_val}")

            if trig_type == "tt":
                if avg_cash_side:
                    msg_parts.append(f"avg_cash_side: {avg_cash_side}")
                if avg_tix_side:
                    msg_parts.append(f"avg_tickets_side: {avg_tix_side}")
                if avg_cash_tot:
                    msg_parts.append(f"avg_cash_total: {avg_cash_tot}")
                if avg_tix_tot:
                    msg_parts.append(f"avg_tickets_total: {avg_tix_tot}")
            else:
                if avg_cash_str:
                    msg_parts.append(f"avg_cash: {avg_cash_str}")
                if avg_tickets_str:
                    msg_parts.append(f"avg_tickets: {avg_tickets_str}")

            if avg_score_str:
                msg_parts.append(f"ai_score: {avg_score_str}")
            if super_score_str:
                msg_parts.append(f"super_ai_score: {super_score_str}")
            if summary_text:
                msg_parts.append(f"ai_summary: {summary_text}")
            if analysis_url:
                msg_parts.append(f"url: {analysis_url}")
            bovada_url = ""
            try:
                from update_live_scores import resolve_bovada_matchup
                bov_info = resolve_bovada_matchup(sport_prefix, home, away)
                bovada_url = (bov_info or {}).get("bovada_url") or ""
            except Exception:
                pass
            if bovada_url:
                msg_parts.append(f"bovada_url: {bovada_url}")
            if vsin_str:
                msg_parts.append(vsin_str)

            msg = " ".join(part for part in msg_parts if part).strip()

            # Channel routing:
            # 1. Health decision trees skip the AI score gate when qualified:
            #    - H10 (10+ health gap) -> always #<sport> (e.g. #nfl)
            #    - Other health leaves -> #<sport> when the pick is on the same side as the average gap
            # 2. EuroLeague -> #euro
            # 3. All other sports (including Soccer #world-cup, #nfl, #nba, #cfb, #hockey, #mlb, #tennis)
            #    are evaluated by evaluate_sport_channel_qualification() using global rules A1/A2
            #    and sport-specific rules B1-B4; non-qualifying plays route to #betsy-knn.
            health_ok, health_reason = health_bypass_decision(group, markets)
            qualifies_sport_ch, sport_ch_reason = evaluate_sport_channel_qualification(
                sport_prefix=sport_prefix,
                market_type=market_type,
                pick_key=pick_key,
                avg_score_num=avg_score_num,
                results=results,
                markets=markets,
                raw_game=raw_game,
                group=group,
            )
            if is_euro:
                alert_channel = "euro"
            elif qualifies_sport_ch:
                alert_channel = sport_channel_for(sport_prefix, default=channel)
                print(f"✅ Sport channel qualified ({alert_channel}) for game {game_id} ({market_type} {pick_key}): {sport_ch_reason}")
            elif health_ok and "solo-carry" not in sport_ch_reason:
                alert_channel = sport_channel_for(sport_prefix, default=channel)
                print(f"🏥 Health decision tree bypasses AI gate for game {game_id} ({market_type} {pick_key}): {health_reason}")
            else:
                if health_reason:
                    print(f"🏥 Health bypass not applied for game {game_id} ({market_type} {pick_key}): {health_reason}")
                print(f"🛡️ Gated to #betsy-knn for game {game_id} ({market_type} {pick_key}): {sport_ch_reason}")
                alert_channel = "betsy-knn"

            if not dry_run:
                sent_state.update(load_sent_state())
                if is_pick_type_already_sent(sent_state, game_id, pick_type, market_type=market_type, pick_key=pick_key, group=all_bucket_trigs):
                    print(f"Skipping duplicate alert for game {game_id} ({pick_type}): already sent by another pass.")
                    continue

            print(f"\n🚀 TRIGGERING 30-MIN SLACK ALERT ({alert_channel}): {msg}")

            post_slack_py = os.path.join(REPO_DIR, "post_slack.py")
            cmd = [sys.executable, post_slack_py, "--alert", msg, alert_channel]
            if dry_run:
                cmd.append("--dry-run")

            try:
                res = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO_DIR)
                print(f"post_slack output: {res.stdout.strip()}")
                if res.returncode == 0:
                    now_iso = timezone.now().isoformat()
                    sent_state[pick_type_dedup_key] = now_iso
                    sent_state[group_dedup_key] = now_iso
                    for t in all_bucket_trigs:
                        t_key = t.get("key")
                        if t_key:
                            sent_state[t_key] = now_iso
                    state_changed = True
                    if not dry_run:
                        save_sent_state(sent_state)
                        try:
                            ts_m = re.findall(r"at ts (\d+\.\d+)", res.stdout or "")
                            if ts_m:
                                from slack_alert_reactions import record_posted_alert_ts
                                record_posted_alert_ts(
                                    group_key=group_dedup_key,
                                    channel_name=alert_channel,
                                    msg_ts=ts_m[-1],
                                    gid=game_id,
                                    market=market_type,
                                    pick=pick_key,
                                    snap_id=str(snapshot.id) if snapshot and getattr(snapshot, "id", None) else None,
                                )
                        except Exception as ts_exc:
                            print(f"Warning recording Slack alert ts: {ts_exc}")
                else:
                    print(f"Error posting slack alert: {res.stderr}")
            except Exception as exc:
                print(f"Failed to execute post_slack.py: {exc}")

    if state_changed and not dry_run:
        save_sent_state(sent_state)


def main():
    parser = argparse.ArgumentParser(description="Check upcoming games starting in < 30 minutes and post Block Kit alerts.")
    parser.add_argument("--dry-run", action="store_true", help="Print alerts without sending to Slack.")
    parser.add_argument("--channel", default="ai-service-plays", help="Slack channel (default: ai-service-plays).")
    args = parser.parse_args()

    check_and_send_alerts(dry_run=args.dry_run, channel=args.channel)


if __name__ == "__main__":
    main()
