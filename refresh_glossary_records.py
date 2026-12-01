#!/usr/bin/env python3
"""
Refreshes all-time Decision Tree & Pre-AI [B] Composite Score records for the
Betsy Glossary (`/betsy/decision-tree/glossary/` and `/glossary/`) by grading
every finalized game in `sports.data` through the live `sports.board` rules.

Outputs: django/sports/glossary_all_time_records.json
"""

import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
DJANGO_DIR = os.path.join(REPO_DIR, "django")
OUT_JSON = os.path.join(DJANGO_DIR, "sports", "glossary_all_time_records.json")

sys.path.insert(0, DJANGO_DIR)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

import django

django.setup()

import psycopg2
from psycopg2.extras import RealDictCursor
from sports.board import (
    _resolve_game_moneyline_odds,
    attach_health_grades,
    compute_side_composite_score,
    evaluate_decision_tree_game,
    normalize_board_row,
)

MAJOR_US_SPORTS = {"NFL", "NBA", "NHL", "MLB", "CBB", "CFB"}


def american_profit(odds_val, outcome: str) -> float:
    if outcome in ("push", None):
        return 0.0
    if outcome == "loss":
        return -1.0
    try:
        o = float(odds_val)
    except (TypeError, ValueError):
        o = -110.0
    if o == 0 or (-100 < o < 100):
        o = -110.0
    return (o / 100.0) if o > 0 else (100.0 / abs(o))


def format_american(val) -> str:
    if val is None:
        return "-110.0"
    v = float(val)
    return f"+{v:.1f}" if v >= 0 else f"{v:.1f}"


def summarize_bucket(wins: int, losses: int, pushes: int, net_units: float, odds_list=None) -> dict:
    n = wins + losses
    win_rate = round(100.0 * wins / n, 1) if n else 0.0
    roi = round(100.0 * net_units / n, 1) if n else 0.0
    record = f"{wins}W - {losses}L" + (f" ({pushes}P)" if pushes else "")
    short_rec = f"{wins}–{losses}"
    avg_odds = format_american(sum(odds_list) / len(odds_list)) if odds_list else "-110.0"
    return {
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "plays_count": n,
        "win_rate": win_rate,
        "record": record,
        "short_record": short_rec,
        "net_units": round(net_units, 2),
        "roi": roi,
        "mean_odds": avg_odds,
    }


def main() -> None:
    t0 = time.time()
    dsn = os.environ.get(
        "SPORTS_DB_DSN",
        "dbname='sports' user='postgres' host='localhost' port='5432'",
    )
    conn = psycopg2.connect(dsn)
    cur = conn.cursor(cursor_factory=RealDictCursor)
    cur.execute(
        """
        SELECT *
        FROM sports.data
        WHERE (is_final IS TRUE OR lower(COALESCE(status, '')) IN ('final', 'finished', 'completed'))
          AND (
              (away_score IS NOT NULL AND home_score IS NOT NULL)
              OR (away_reg_score IS NOT NULL AND home_reg_score IS NOT NULL)
          )
        ORDER BY id ASC
        """
    )

    leaf_stats = defaultdict(
        lambda: {
            "wins": 0,
            "losses": 0,
            "pushes": 0,
            "net_units": 0.0,
            "odds_list": [],
            "by_market": defaultdict(lambda: [0, 0, 0]),
            "by_side": defaultdict(lambda: [0, 0, 0]),
        }
    )

    comp_slices = defaultdict(lambda: {"wins": 0, "losses": 0, "pushes": 0, "net_units": 0.0})
    comp_total_markets = 0
    total_games = 0
    min_date = None
    max_date = None

    batch_size = 4000
    while True:
        raw_batch = cur.fetchmany(batch_size)
        if not raw_batch:
            break
        raw_dicts = [dict(r) for r in raw_batch]
        total_games += len(raw_dicts)

        for rd in raw_dicts:
            d = rd.get("date")
            if d is not None:
                ds = str(d)[:10]
                if min_date is None or ds < min_date:
                    min_date = ds
                if max_date is None or ds > max_date:
                    max_date = ds

        rows = [normalize_board_row(r) for r in raw_dicts]
        attach_health_grades(rows)

        for row in rows:
            sport = (row.get("sport") or "").upper()
            markets = row.get("markets") or []
            mkts_by_key = {m.get("key"): m for m in markets}

            # 1. Decision Tree Evaluation (exact live rules in sports.board)
            dt_eval = evaluate_decision_tree_game(row, ruleset="default", min_sources=2)
            if dt_eval.get("qualifies"):
                a_ml, h_ml = _resolve_game_moneyline_odds(row)
                for play in dt_eval.get("plays", []):
                    lid = play.get("leaf_id")
                    m_key = play.get("market_key")
                    pick = play.get("recommended_pick")
                    m_obj = mkts_by_key.get(m_key)
                    win_side = m_obj.get("winning_side") if m_obj else None

                    if win_side is None:
                        continue
                    if win_side in ("push", "draw"):
                        outcome = "loss" if (m_key == "moneyline" and win_side == "draw") else "push"
                    else:
                        outcome = "win" if (pick == win_side) else "loss"

                    st = leaf_stats[lid]
                    if outcome == "push":
                        st["pushes"] += 1
                        st["by_market"][m_key][2] += 1
                        st["by_side"][pick][2] += 1
                        continue

                    if m_key == "moneyline":
                        odds_used = a_ml if pick == "away" else h_ml
                        if odds_used is None:
                            odds_used = -110.0
                    else:
                        odds_used = -110.0

                    profit = american_profit(odds_used, outcome)
                    st["net_units"] += profit
                    st["odds_list"].append(float(odds_used))
                    idx = 0 if outcome == "win" else 1
                    st["wins" if outcome == "win" else "losses"] += 1
                    st["by_market"][m_key][idx] += 1
                    st["by_side"][pick][idx] += 1

            # 2. Pre-AI [B] Composite Score Threshold Evaluation (using exact compute_side_composite_score)
            if sport in MAJOR_US_SPORTS:
                a_ml, h_ml = _resolve_game_moneyline_odds(row)
                for m in markets:
                    m_key = m.get("key")
                    if m_key not in ("spread", "moneyline", "total"):
                        continue
                    win_side = m.get("winning_side")
                    if win_side is None or win_side == "push":
                        continue
                    src_cnt = int(
                        m.get("source_count")
                        or len([s for s in (m.get("sources") or []) if s.get("gap") is not None])
                    )
                    if src_cnt < 2:
                        continue

                    side_pair = ("under", "over") if m_key == "total" else ("away", "home")
                    s0 = compute_side_composite_score(row, m, side_pair[0])
                    s1 = compute_side_composite_score(row, m, side_pair[1])
                    pick, best = (side_pair[0], s0) if s0["pre_ai"] >= s1["pre_ai"] else (side_pair[1], s1)
                    pre_b = int(best["pre_ai"] or 0)
                    if pre_b <= 0:
                        continue

                    comp_total_markets += 1
                    won = (pick == win_side)
                    side_dir = 1.0 if pick in ("home", "over") else -1.0
                    agree_cnt = sum(
                        1
                        for s in (m.get("sources") or [])
                        if s.get("gap") is not None and (side_dir * float(s["gap"])) >= 5.0
                    )

                    def _add(slice_key: str, odds_v: float = -110.0):
                        s = comp_slices[slice_key]
                        if won:
                            s["wins"] += 1
                            s["net_units"] += american_profit(odds_v, "win")
                        else:
                            s["losses"] += 1
                            s["net_units"] -= 1.0

                    if sport == "NFL" and m_key in ("spread", "total") and pre_b >= 44:
                        _add("nfl_sp_tot_44")
                    if sport == "NBA" and m_key in ("spread", "total") and pre_b >= 44:
                        _add("nba_sp_tot_44")
                    if sport == "NHL" and m_key == "moneyline" and pre_b >= 36:
                        pick_ml = a_ml if pick == "away" else h_ml
                        if pick_ml is not None and -175 <= float(pick_ml) <= 175:
                            _add("nhl_ml_comp_36", float(pick_ml))
                    if m_key == "total":
                        if pre_b >= 50:
                            _add("us_totals_50")
                        if pre_b >= 52:
                            _add("us_totals_52")
                    if sport == "MLB" and m_key in ("spread", "total") and pre_b >= 50:
                        _add("mlb_50")
                    if sport == "CBB" and m_key in ("spread", "total") and pre_b >= 50:
                        _add("cbb_50")
                    if sport == "CFB" and m_key in ("spread", "total") and pre_b >= 53:
                        _add("cfb_53")
                    # 5+ Agreeing Books across standard -110 Spreads & Totals (excluding NHL pucklines & longshot MLs)
                    if agree_cnt >= 5 and (
                        m_key == "total" or (m_key == "spread" and sport != "NHL")
                    ):
                        if pre_b >= 54:
                            _add("books5_54")
                        if pre_b >= 57:
                            _add("books5_57")

    cur.close()
    conn.close()

    leaves_out = {}
    for lid, st in sorted(leaf_stats.items()):
        entry = summarize_bucket(st["wins"], st["losses"], st["pushes"], st["net_units"], st["odds_list"])
        entry["by_market"] = dict(st["by_market"])
        entry["by_side"] = dict(st["by_side"])
        leaves_out[lid] = entry

    comp_out = {
        k: summarize_bucket(s["wins"], s["losses"], s["pushes"], s["net_units"])
        for k, s in sorted(comp_slices.items())
    }

    # Section rollups
    section_groups = {
        "multi_sport": ["sharp_steam", "public_fade"],
        "health": ["H10", "Dog", "SharpDog", "SharpFav", "ShortSpreadFav", "SteamFav", "NbaHealthDog", "NbaFadeHealthFav", "NbaSharpDog"],
        "tennis": ["dog_steam", "fade_dog", "Ten_ShortFav_DKFade", "Ten_SharpSteam_LM", "fade_under", "over_steam"],
        "nba_pre": ["NbaPreseasonGapLM"],
        "euro": ["EUR_RoadDog_MLCash", "EUR_HomeDog_SpCash", "EUR_HomeDog_PublicFadeML", "EUR_HomeFav_DualSharp"],
        "cbb": [
            "CBB_Covers_Top10_DoubleFade",
            "CBB_DK_PK_DualSharp",
            "CBB_MLSpillover_Spread",
            "CBB_Covers_PublicFade_SBD",
            "CBB_CompetitiveDog_Sharp",
            "CBB_Fade_PublicOver_Under",
            "CBB_EarlySeason_Inflated_Under",
        ],
        "pp": [
            "PP_CBB_PKvsPPDog",
            "PP_NBA_SharpVsRetail",
            "PP_NBA_DualSharp",
            "PP_Spread_FadeSteam",
            "PP_Spread_DKConfirm",
            "PP_NBA_Tot_SharpCons",
            "PP_Tot_CashSteam",
            "PP_CFB_Tot_TripleSharp",
            "PP_MLB_Tot_PPvsDK",
        ],
    }

    sections_out = {}
    for sec_key, lids in section_groups.items():
        w = sum(leaves_out.get(lid, {}).get("wins", 0) for lid in lids)
        l = sum(leaves_out.get(lid, {}).get("losses", 0) for lid in lids)
        p = sum(leaves_out.get(lid, {}).get("pushes", 0) for lid in lids)
        u = sum(leaves_out.get(lid, {}).get("net_units", 0.0) for lid in lids)
        sections_out[sec_key] = summarize_bucket(w, l, p, u)

    now = datetime.now()
    payload = {
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S EST"),
        "updated_date_label": now.strftime("%b %d, %Y").replace(" 0", " "),
        "total_games_audited": total_games,
        "total_us_markets_audited": comp_total_markets,
        "date_min": min_date,
        "date_max": max_date,
        "leaves": leaves_out,
        "sections": sections_out,
        "composite_b": comp_out,
    }

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)

    elapsed = time.time() - t0
    print(f"Wrote {OUT_JSON} in {elapsed:.1f}s ({total_games:,} games, {comp_total_markets:,} Major US markets)")
    print("\n=== PRE-AI [B] THRESHOLDS (compute_side_composite_score) ===")
    for k in ("nfl_sp_tot_44", "nba_sp_tot_44", "nhl_ml_comp_36", "us_totals_50", "us_totals_52", "mlb_50", "cbb_50", "cfb_53", "books5_54", "books5_57"):
        c = comp_out.get(k, {})
        print(f"  {k:18s}: {c.get('win_rate', 0):5.1f}% ({c.get('short_record', '0-0')}, {c.get('plays_count', 0)} plays, {c.get('net_units', 0):+.2f}u, {c.get('roi', 0):+.1f}% ROI)")
    print("\n=== SECTION ROLLUPS ===")
    for sk, sv in sections_out.items():
        print(f"  {sk:14s}: {sv['win_rate']:5.1f}% ({sv['record']}, {sv['net_units']:+.2f}u, {sv['roi']:+.1f}% ROI)")


if __name__ == "__main__":
    main()
