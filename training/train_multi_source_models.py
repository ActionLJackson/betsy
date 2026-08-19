#!/usr/bin/env python3
"""
Betsy Machine Learning & Decision Tree Optimizer for 3+ Source Sports
---------------------------------------------------------------------
Analyzes MLB, WNBA, and other multi-source sports across Spread, Moneyline, and Total.
Builds on baseline high-conviction signals (Gap >= 85, Combined Side >= 100, TT >= 175)
and enhances them with ticket minority magnitude, average bet size, Pikkit % line movement,
and AI model scores from temp.picks (OpenAI, Gemini, Claude, Betsy, Grok, and Avg AI score).

Usage:
    python3 training/train_multi_source_models.py --sports MLB,WNBA --max-depth 4
    python3 training/train_multi_source_models.py --sports MLB --min-sources 3
    python3 training/train_multi_source_models.py --sports ALL --max-depth 4
"""

import sys
import os
import argparse
import datetime
from datetime import timedelta
import numpy as np
import pandas as pd
import psycopg2
from types import ModuleType
from unittest.mock import MagicMock

# Sklearn imports
from sklearn.tree import DecisionTreeClassifier, DecisionTreeRegressor, export_text
from sklearn.ensemble import (
    RandomForestClassifier,
    RandomForestRegressor,
    GradientBoostingRegressor,
    GradientBoostingClassifier,
)
from sklearn.model_selection import StratifiedKFold, KFold, cross_val_score

# Set up Django environment mocks for board.py
repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(repo_root, "django"))
sys.path.insert(0, repo_root)

django_mod = ModuleType('django')
django_db = ModuleType('django.db')
real_conn = psycopg2.connect('dbname=sports user=postgres host=localhost port=5432')
django_db.connection = real_conn
django_mod.db = django_db
sys.modules['django'] = django_mod
sys.modules['django.db'] = django_db
for m in ['django.utils', 'django.utils.timezone', 'django.conf', 'sports.models']:
    sys.modules[m] = MagicMock()

from sports.board import fetch_board_rows, attach_consensus

def parse_args():
    parser = argparse.ArgumentParser(description="Multi-Source ML & Decision Tree Optimizer")
    parser.add_argument(
        "--sports",
        type=str,
        default="MLB,WNBA",
        help="Comma-separated list of sports (e.g. 'MLB,WNBA' or 'MLB' or 'ALL')",
    )
    parser.add_argument(
        "--min-sources",
        type=int,
        default=3,
        help="Minimum number of matched sources (default: 3)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=90,
        help="Number of days to look back (default: 90)",
    )
    parser.add_argument(
        "--max-depth",
        type=int,
        default=4,
        help="Maximum depth for Decision Tree (default: 4)",
    )
    parser.add_argument(
        "--min-samples-leaf",
        type=int,
        default=10,
        help="Minimum samples per leaf (default: 10)",
    )
    return parser.parse_args()

def main():
    args = parse_args()
    sports_filter = [s.strip().upper() for s in args.sports.split(",") if s.strip()]
    is_all_sports = "ALL" in sports_filter
    
    print("="*95)
    print(f"BETSY MULTI-SOURCE ML OPTIMIZER (3+ SOURCES)")
    print(f"Sports Target     : {', '.join(sports_filter)}")
    print(f"Min Sources       : {args.min_sources}")
    print(f"Lookback Days     : {args.days} days")
    print(f"DecisionTree Depth: {args.max_depth} (Min Leaf: {args.min_samples_leaf})")
    print("="*95)
    
    today = datetime.date.today()
    start_date = today - timedelta(days=args.days)
    
    rows = fetch_board_rows(
        board_date=None,
        sport="ALL",
        is_historical=True,
        start_date=start_date,
        end_date=today,
    )
    attach_consensus(rows, {}, {})
    
    # Query database for raw columns from sports.data
    cur = real_conn.cursor()
    cur.execute("""
        SELECT id, sport, away_team, home_team, wager_sum, total_wagered_pk, num_bets_pk, raw_tix_sum,
               lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
               open, line_spread_dk, open_t, line_total_dk, open_ml, line_moneyline_dk,
               close_spread_pk, close_total_pk, close_ml_pk, close_ml,
               cover, cover_t, cover_ml, home_score, away_score
        FROM sports.data
        WHERE is_final = True;
    """)
    cols = [c[0] for c in cur.description]
    raw_db_by_id = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    
    # Query database for AI scores and expert picks from temp.picks grouped by sports_data_id
    cur.execute("""
        SELECT 
            sports_data_id,
            count(*) as vsin_pick_cnt,
            avg(score) as avg_score_betsy,
            avg(score_openai) as avg_score_openai,
            avg(score_gemini) as avg_score_gemini,
            avg(score_claude) as avg_score_claude,
            avg(score_ai) as avg_score_ai,
            avg(score_grok) as avg_score_grok,
            avg(average_score) as avg_overall_score
        FROM temp.picks
        WHERE sports_data_id IS NOT NULL AND sports_data_id > 0
        GROUP BY sports_data_id;
    """)
    ai_cols = [c[0] for c in cur.description]
    ai_scores_by_id = {r[0]: dict(zip(ai_cols, r)) for r in cur.fetchall()}
    print(f"Loaded AI Scores for {len(ai_scores_by_id)} historical games from temp.picks.")
    
    data_records = []
    
    for r in rows:
        sport = (r.get("sport") or "").upper().strip()
        if not is_all_sports and not any(s in sport for s in sports_filter):
            continue
            
        gid = r.get("id")
        raw = raw_db_by_id.get(gid) or {}
        ai_data = ai_scores_by_id.get(gid) or {}
        
        # Extract AI Score features for this game
        vsin_pick_cnt = float(ai_data.get("vsin_pick_cnt") or 0)
        has_vsin_pick = 1 if vsin_pick_cnt > 0 else 0
        
        # Individual AI model scores (default 0.0 if not available)
        sc_openai = float(ai_data.get("avg_score_openai") or 0.0)
        sc_gemini = float(ai_data.get("avg_score_gemini") or 0.0)
        sc_claude = float(ai_data.get("avg_score_claude") or 0.0)
        sc_betsy = float(ai_data.get("avg_score_betsy") or ai_data.get("avg_score_ai") or 0.0)
        sc_grok = float(ai_data.get("avg_score_grok") or 0.0)
        
        # Calculate overall non-null average AI score
        valid_ai_scores = [s for s in [sc_openai, sc_gemini, sc_claude, sc_betsy, sc_grok] if s > 0.0]
        sc_avg = sum(valid_ai_scores) / len(valid_ai_scores) if valid_ai_scores else float(ai_data.get("avg_overall_score") or 0.0)
        has_ai_score = 1 if (valid_ai_scores or sc_avg > 0) else 0
        is_ai_high = 1 if sc_avg >= 7.8 else 0
        
        vol_pk = float(raw.get("total_wagered_pk") or 0.0)
        vol_sum = float(raw.get("wager_sum") or 0.0)
        vol = max(vol_pk, vol_sum)
        num_bets = int(raw.get("num_bets_pk") or 0)
        avg_bet_size = vol / num_bets if num_bets > 0 else 0.0
        
        lm_sp_val = float(raw.get("lm_spread_change_pk") or 0.0)
        lm_tot_val = float(raw.get("lm_total_change_pk") or 0.0)
        lm_ml_val = float(raw.get("lm_ml_change_pk") or 0.0)
        
        # Odds resolution: DK is away, PK/close_ml is home
        dk_away = raw.get("line_moneyline_dk")
        pk_home = raw.get("close_ml_pk")
        if pk_home is None or pk_home == 0:
            pk_home = raw.get("close_ml")
            
        away_odds, home_odds = None, None
        if dk_away is not None:
            try:
                away_odds = float(dk_away)
                home_odds = - (away_odds + 20) if away_odds > 0 else (abs(away_odds) - 20)
            except (ValueError, TypeError):
                pass
        elif pk_home is not None and pk_home != 0:
            try:
                home_odds = float(pk_home)
                away_odds = - (home_odds + 20) if home_odds > 0 else (abs(home_odds) - 20)
            except (ValueError, TypeError):
                pass
                
        markets = r.get("markets", [])
        sp_m = next((m for m in markets if m.get("key") == "spread"), {})
        tot_m = next((m for m in markets if m.get("key") == "total"), {})
        ml_m = next((m for m in markets if m.get("key") == "moneyline"), {})
        
        sp_gap = float(sp_m.get("combined_gap") or 0.0)
        tot_gap = float(tot_m.get("combined_gap") or 0.0)
        ml_gap = float(ml_m.get("combined_gap") or 0.0)
        
        # Combined Side Gap = Spread + ML (sum of side gaps in same direction)
        side_gaps = [g for g in [sp_gap, ml_gap] if g != 0.0]
        combined_side_gap = abs(sum(side_gaps)) if side_gaps else 0.0
        
        for m in markets:
            m_key = m.get("key")
            gap = m.get("combined_gap")
            sharp = m.get("sharp_pick")
            win_side = m.get("winning_side")
            src_cnt = m.get("source_count", 0)
            sources = m.get("sources", [])
            
            if gap is None or not sharp or not win_side or src_cnt < args.min_sources:
                continue
                
            f_gap = float(gap)
            abs_gap = abs(f_gap)
            avg_gap = abs_gap / src_cnt
            is_win = 1 if sharp == win_side else 0
            
            # Unit P/L (1u risk)
            pick_odds = None
            if m_key == "moneyline":
                pick_odds = home_odds if sharp == "home" else away_odds
                if pick_odds is not None:
                    if is_win:
                        unit_pl = (pick_odds / 100.0) if pick_odds > 0 else (100.0 / abs(pick_odds))
                    else:
                        unit_pl = -1.0
                else:
                    unit_pl = 0.909 if is_win else -1.0
            else:
                unit_pl = 0.909 if is_win else -1.0
                
            # Public tickets on sharp side vs opposing side
            valid_tickets = [s["tickets"] for s in sources if s.get("tickets") is not None]
            avg_tix_home = sum(valid_tickets) / len(valid_tickets) if valid_tickets else 50.0
            
            if m_key == "total":
                sharp_tickets = avg_tix_home if sharp == "over" else (100.0 - avg_tix_home)
            else:
                sharp_tickets = avg_tix_home if sharp == "home" else (100.0 - avg_tix_home)
                
            ticket_minority_mag = 50.0 - sharp_tickets
            
            # Line Movement for this market:
            sharp_lm_move = 0.0
            if m_key == "spread":
                sharp_lm_move = -lm_sp_val if sharp == "home" else lm_sp_val
            elif m_key == "total":
                sharp_lm_move = lm_tot_val if sharp == "over" else -lm_tot_val
            elif m_key == "moneyline":
                sharp_lm_move = -lm_ml_val if sharp == "home" else lm_ml_val
                
            is_rlm_2pct = 1 if (sharp_tickets <= 50.0 and sharp_lm_move >= 1.95) else 0
            is_resistance = 1 if (sharp_tickets <= 48.0 and sharp_lm_move >= -0.1) else 0
            
            # Baseline Flags
            is_gap_85 = 1 if abs_gap >= 85.0 else 0
            is_side_100 = 1 if combined_side_gap >= 100.0 and m_key in ("spread", "moneyline") else 0
            
            data_records.append({
                "gid": gid,
                "sport": sport,
                "market": m_key,
                "is_spread": 1 if m_key == "spread" else 0,
                "is_total": 1 if m_key == "total" else 0,
                "is_ml": 1 if m_key == "moneyline" else 0,
                "sharp_pick": sharp,
                "gap": abs_gap,
                "avg_gap": avg_gap,
                "source_count": src_cnt,
                "combined_side_gap": combined_side_gap,
                "sharp_tickets": sharp_tickets,
                "ticket_minority_mag": ticket_minority_mag,
                "vol_k": vol / 1000.0,
                "num_bets": num_bets,
                "avg_bet_size": avg_bet_size,
                "sharp_lm_move": sharp_lm_move,
                "is_rlm_2pct": is_rlm_2pct,
                "is_resistance": is_resistance,
                "is_gap_85": is_gap_85,
                "is_side_100": is_side_100,
                # AI Score Features from temp.picks
                "vsin_pick_cnt": vsin_pick_cnt,
                "has_vsin_pick": has_vsin_pick,
                "sc_openai": sc_openai,
                "sc_gemini": sc_gemini,
                "sc_claude": sc_claude,
                "sc_betsy": sc_betsy,
                "sc_grok": sc_grok,
                "sc_avg": sc_avg,
                "has_ai_score": has_ai_score,
                "is_ai_high": is_ai_high,
                "is_win": is_win,
                "unit_pl": unit_pl,
            })
            
    df = pd.DataFrame(data_records)
    print(f"\nTotal Multi-Source Plays Extracted: {len(df)}")
    print(f"Markets Breakdown:\n{df['market'].value_counts()}\n")
    print(f"Sports Breakdown:\n{df['sport'].value_counts()}\n")
    
    if len(df) == 0:
        print("No plays found matching criteria.")
        return
        
    feature_cols = [
        "is_spread", "is_total", "is_ml", "gap", "avg_gap", "source_count",
        "combined_side_gap", "sharp_tickets", "ticket_minority_mag",
        "vol_k", "avg_bet_size", "sharp_lm_move", "is_rlm_2pct", "is_resistance",
        # AI Features
        "vsin_pick_cnt", "has_vsin_pick", "sc_openai", "sc_gemini", "sc_claude",
        "sc_betsy", "sc_grok", "sc_avg", "has_ai_score", "is_ai_high"
    ]
    
    def eval_group(title, sub):
        n = len(sub)
        if n == 0:
            print(f"{title:<68} | No plays")
            return
        w = int(sub["is_win"].sum())
        l = n - w
        pct = (w / n) * 100
        net_u = sub["unit_pl"].sum()
        roi = (net_u / n) * 100
        print(f"{title:<68} | {pct:5.1f}% ({w:2d}W - {l:2d}L) | Net: {net_u:+6.2f}u | ROI: {roi:+5.1f}% | Plays: {n:3d}")

    # ==========================================================================
    # SECTION 1: GRADIENT BOOSTING FEATURE IMPORTANCE (WITH AI SCORES)
    # ==========================================================================
    print("="*95)
    print("SECTION 1: FEATURE IMPORTANCE RANKING (INCLUDING AI SCORES)")
    print("="*95)
    
    X = df[feature_cols]
    y_reg = df["unit_pl"]
    y_cls = df["is_win"]
    
    gb = GradientBoostingRegressor(n_estimators=100, max_depth=3, learning_rate=0.05, random_state=42)
    gb.fit(X, y_reg)
    
    importances = pd.Series(gb.feature_importances_, index=feature_cols).sort_values(ascending=False)
    print("Feature Importances for Multi-Source Unit ROI:")
    for f, imp in importances.items():
        if imp > 0.005:
            print(f"  • {f:<22}: {imp:.4f} ({imp*100:4.1f}%)")

    # ==========================================================================
    # SECTION 2: DECISION TREE EXTRACTION (MAX DEPTH = 4)
    # ==========================================================================
    print("\n" + "="*95)
    print(f"SECTION 2: EXTRACTED DECISION TREE RULES (MAX DEPTH = {args.max_depth})")
    print("="*95)
    
    dt = DecisionTreeRegressor(max_depth=args.max_depth, min_samples_leaf=args.min_samples_leaf, random_state=42)
    dt.fit(X, y_reg)
    print("Decision Tree Hierarchy:\n" + export_text(dt, feature_names=feature_cols))

    # ==========================================================================
    # SECTION 3: DECISION TREE LEAF EVALUATION (ALL LEAVES TESTED)
    # ==========================================================================
    print("\n" + "="*95)
    print("SECTION 3: EMPIRICAL LEAF PERFORMANCE BREAKDOWN")
    print("="*95)
    
    # Assign each sample in df to its decision tree leaf
    df["leaf_id"] = dt.apply(X)
    
    leaf_summary = []
    for lid, grp in df.groupby("leaf_id"):
        n = len(grp)
        w = int(grp["is_win"].sum())
        l = n - w
        pct = (w / n) * 100
        net_u = grp["unit_pl"].sum()
        roi = (net_u / n) * 100
        avg_units_per_play = net_u / n
        leaf_summary.append({
            "leaf_id": lid,
            "plays": n,
            "wins": w,
            "losses": l,
            "win_rate": pct,
            "net_units": net_u,
            "roi": roi,
            "avg_units": avg_units_per_play,
        })
        
    leaf_df = pd.DataFrame(leaf_summary).sort_values(by="avg_units", ascending=False)
    
    print(f"{'Leaf ID':<9} | {'Plays':<6} | {'Record':<10} | {'Win Rate':<9} | {'Net Units':<10} | {'ROI %':<8} | {'Avg Units/Play'}")
    print("-" * 85)
    for _, lr in leaf_df.iterrows():
        print(f"Leaf {int(lr['leaf_id']):<4} | {int(lr['plays']):3d}    | {int(lr['wins']):2d}W - {int(lr['losses']):2d}L | {lr['win_rate']:6.1f}%   | {lr['net_units']:+7.2f}u   | {lr['roi']:+6.1f}% | {lr['avg_units']:+5.2f}u / play")

    # ==========================================================================
    # SECTION 4: BASELINE vs. AI-ENHANCED COMPOSITE RULES
    # ==========================================================================
    print("\n" + "="*95)
    print("SECTION 4: BASELINE vs. AI-ENHANCED COMPOSITE STRATEGIES")
    print("="*95)
    
    # Baseline: Combined Side Gap >= 100
    eval_group("BASELINE: Combined Side Gap >= 100", df[df["is_side_100"] == 1])
    
    # AI Enhancement 1: Combined Side >= 100 + AI Score >= 7.8
    eval_group("AI ENHANCED 1: Combined Side >= 100 + AI Score >= 7.8", df[(df["is_side_100"] == 1) & (df["sc_avg"] >= 7.8)])
    
    # AI Enhancement 2: Combined Side >= 100 + Has VSiN Pick
    eval_group("AI ENHANCED 2: Combined Side >= 100 + Has VSiN Pick", df[(df["is_side_100"] == 1) & (df["has_vsin_pick"] == 1)])
    
    # AI Enhancement 3: Combined Side >= 100 + (AI Score >= 7.5 OR OpenAI >= 8.0)
    eval_group("AI ENHANCED 3: Combined Side >= 100 + (Avg AI >= 7.5 | OpenAI >= 8.0)", df[(df["is_side_100"] == 1) & ((df["sc_avg"] >= 7.5) | (df["sc_openai"] >= 8.0))])

    # AI Enhancement 4: Gap >= 80 + AI Score >= 7.8
    eval_group("AI ENHANCED 4: Individual Gap >= 80 + AI Score >= 7.8", df[(df["gap"] >= 80) & (df["sc_avg"] >= 7.8)])

if __name__ == "__main__":
    main()
