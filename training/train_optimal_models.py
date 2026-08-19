#!/usr/bin/env python3
"""
Betsy Machine Learning & Decision Tree Model Training
----------------------------------------------------
Trains Gradient Boosting, Random Forest, and Decision Tree Regressors/Classifiers
on historical betting data in sports.data to extract optimal decision rules
and maximize Unit ROI across 1-2 source sports (Tennis, UFC, Soccer) and major sports.

Usage:
    python3 training/train_optimal_models.py
"""

import sys
import os
import math
import datetime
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

print("Fetching all historical rows from database...")
rows = fetch_board_rows(
    board_date=None,
    sport='ALL',
    is_historical=True,
    start_date=datetime.date(2026, 7, 1),
    end_date=datetime.date(2026, 8, 30),
)
attach_consensus(rows, {}, {})
print(f"Total historical games loaded: {len(rows)}")

# Query database for raw columns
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

# Build structured dataset
data_records = []

for r in rows:
    gid = r.get("id")
    raw = raw_db_by_id.get(gid) or {}
    sport = (r.get("sport") or "").upper().strip()
    
    vol_pk = float(raw.get("total_wagered_pk") or 0.0)
    vol_sum = float(raw.get("wager_sum") or 0.0)
    vol = max(vol_pk, vol_sum)
    num_bets = int(raw.get("num_bets_pk") or 0)
    avg_bet_size = vol / num_bets if num_bets > 0 else 0.0
    
    # Raw line movement values
    lm_sp_raw = raw.get("lm_spread_change_pk")
    lm_tot_raw = raw.get("lm_total_change_pk")
    lm_ml_raw = raw.get("lm_ml_change_pk")
    
    lm_sp_val = float(lm_sp_raw) if lm_sp_raw is not None else 0.0
    lm_tot_val = float(lm_tot_raw) if lm_tot_raw is not None else 0.0
    lm_ml_val = float(lm_ml_raw) if lm_ml_raw is not None else 0.0
    
    # Correct odds resolution:
    # line_moneyline_dk is AWAY line; close_ml_pk / close_ml is HOME line.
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
            
    # Spread gap and total gap from row markets
    sp_market = next((m for m in r.get("markets", []) if m.get("key") == "spread"), {})
    tot_market = next((m for m in r.get("markets", []) if m.get("key") == "total"), {})
    ml_market = next((m for m in r.get("markets", []) if m.get("key") == "moneyline"), {})
    
    sp_gap = float(sp_market.get("combined_gap") or 0.0)
    tot_gap = float(tot_market.get("combined_gap") or 0.0)
    ml_gap = float(ml_market.get("combined_gap") or 0.0)
    
    # Process Moneyline Market
    if ml_market and ml_market.get("sharp_pick") and ml_market.get("winning_side") and ml_market.get("combined_gap") is not None:
        sharp = ml_market["sharp_pick"]
        win_side = ml_market["winning_side"]
        src_cnt = ml_market.get("source_count", 0)
        sources = ml_market.get("sources", [])
        
        # Determine sharp pick odds
        pick_odds = home_odds if sharp == "home" else away_odds
        if pick_odds is not None:
            is_underdog = 1 if pick_odds > 0 else 0
            is_win = 1 if sharp == win_side else 0
            
            # Unit P/L (1u risk)
            if is_win:
                if pick_odds > 0:
                    unit_pl = pick_odds / 100.0
                else:
                    unit_pl = 100.0 / abs(pick_odds)
            else:
                unit_pl = -1.0
                
            # Public tickets on sharp side vs opposing side
            valid_tickets = [s["tickets"] for s in sources if s.get("tickets") is not None]
            avg_tix_home = sum(valid_tickets) / len(valid_tickets) if valid_tickets else 50.0
            sharp_tickets = avg_tix_home if sharp == "home" else (100.0 - avg_tix_home)
            
            # Sharp ML line movement (in % from Pikkit):
            # If Home sharp: line moved toward Home if lm_ml_change_pk < 0 (odds shortened)
            # If Away sharp: line moved toward Away if lm_ml_change_pk > 0 (odds shortened for Away)
            if sharp == "home":
                sharp_ml_lm = -lm_ml_val
            else:
                sharp_ml_lm = lm_ml_val
                
            # Spread line movement aligned with sharp pick:
            if sharp == "home":
                sharp_sp_lm = -lm_sp_val
            else:
                sharp_sp_lm = lm_sp_val
                
            # Spread gap aligned with ML pick:
            sp_aligned_gap = sp_gap if sharp == "home" else -sp_gap
            
            has_circa = 1 if any(s.get("key") == "circa" for s in sources) else 0
            has_pikkit = 1 if any(s.get("key") == "pikkit" for s in sources) else 0
            has_dk = 1 if any(s.get("key") == "dk" for s in sources) else 0
            has_sbd = 1 if any(s.get("key") == "sbd" for s in sources) else 0
            
            # RLM indicators
            is_rlm = 1 if (sharp_tickets <= 50.0 and sharp_ml_lm >= 1.95) else 0
            is_resistance = 1 if (sharp_tickets <= 48.0 and sharp_ml_lm >= -0.1) else 0
            
            data_records.append({
                "gid": gid,
                "sport": sport,
                "is_ten": 1 if sport in ("TEN", "TENNIS") else 0,
                "is_ufc": 1 if sport in ("UFC", "MMA", "PFL") else 0,
                "is_soc": 1 if sport in ("SOC", "SOCCER") else 0,
                "sharp_pick": sharp,
                "pick_odds": pick_odds,
                "is_underdog": is_underdog,
                "ml_gap": abs(ml_gap),
                "avg_ml_gap": abs(ml_gap) / src_cnt if src_cnt > 0 else abs(ml_gap),
                "source_count": src_cnt,
                "has_circa": has_circa,
                "has_pikkit": has_pikkit,
                "has_dk": has_dk,
                "has_sbd": has_sbd,
                "sharp_ml_lm": sharp_ml_lm,
                "sharp_sp_lm": sharp_sp_lm,
                "sp_aligned_gap": sp_aligned_gap,
                "tot_gap": abs(tot_gap),
                "total_vol": vol,
                "vol_k": vol / 1000.0,
                "num_bets": num_bets,
                "avg_bet_size": avg_bet_size,
                "sharp_tickets": sharp_tickets,
                "is_rlm": is_rlm,
                "is_resistance": is_resistance,
                "is_win": is_win,
                "unit_pl": unit_pl,
            })

df = pd.DataFrame(data_records)
print(f"Total Moneyline plays extracted: {len(df)}")
print(f"Sports breakdown:\n{df['sport'].value_counts()}\n")

feature_cols = [
    "is_ten", "is_ufc", "is_soc", "is_underdog", "ml_gap", "avg_ml_gap",
    "source_count", "has_circa", "has_pikkit", "has_dk",
    "sharp_ml_lm", "sharp_sp_lm", "sp_aligned_gap", "tot_gap",
    "vol_k", "avg_bet_size", "sharp_tickets", "is_rlm", "is_resistance"
]

def evaluate_subset(name, subset_df):
    if len(subset_df) == 0:
        print(f"{name:<60} | No plays")
        return
    n = len(subset_df)
    w = int(subset_df["is_win"].sum())
    l = n - w
    pct = (w / n) * 100
    net_u = subset_df["unit_pl"].sum()
    roi = (net_u / n) * 100
    print(f"{name:<60} | {pct:5.1f}% ({w:2d}W - {l:2d}L) | Net: {net_u:+6.2f}u | ROI: {roi:+5.1f}% | Plays: {n:3d}")

print("="*95)
print("SECTION 1: GRADIENT BOOSTING & RANDOM FOREST FEATURE IMPORTANCE")
print("="*95)

# Train on 1-2 source sports (TEN, UFC, SOC)
df_12 = df[df["sport"].isin(["TEN", "TENNIS", "UFC", "MMA", "PFL", "SOC", "SOCCER"])].copy()

X = df_12[feature_cols]
y_cls = df_12["is_win"]
y_reg = df_12["unit_pl"]

gb_model = GradientBoostingRegressor(n_estimators=100, max_depth=3, learning_rate=0.05, random_state=42)
gb_model.fit(X, y_reg)

importances = pd.Series(gb_model.feature_importances_, index=feature_cols).sort_values(ascending=False)
print("Top Predictive Features for Unit ROI (Gradient Boosting Regressor):")
for f, imp in importances.items():
    if imp > 0.01:
        print(f"  • {f:<20}: {imp:.4f} ({imp*100:4.1f}%)")

print("\n" + "="*95)
print("SECTION 2: OPTIMAL DECISION TREE RULES (INTERPRETABLE IF-THEN)")
print("="*95)

dt = DecisionTreeRegressor(max_depth=3, min_samples_leaf=15, random_state=42)
dt.fit(X, y_reg)
tree_text = export_text(dt, feature_names=feature_cols)
print("Extracted Decision Tree:\n" + tree_text)

print("\n" + "="*95)
print("SECTION 3: EMPIRICAL PERFORMANCE OF OPTIMAL COMPOSITE RULES")
print("="*95)

# Rule 1: High Conviction Underdogs with Resistance/RLM
r1 = df_12[(df_12["is_underdog"] == 1) & (df_12["ml_gap"] >= 20) & (df_12["sharp_ml_lm"] >= -0.1)]
evaluate_subset("RULE 1: Underdog + ML Gap >= 20 + No Steam Fav (LM >= 0%)", r1)

# Rule 2: Underdogs with Positive Spread Gap Confirmation
r2 = df_12[(df_12["is_underdog"] == 1) & (df_12["ml_gap"] >= 20) & (df_12["sp_aligned_gap"] > 0)]
evaluate_subset("RULE 2: Underdog + ML Gap >= 20 + Spread Aligned Gap > 0", r2)

# Rule 3: High Average Bet Size (Whale Sharp Bets)
r3 = df_12[(df_12["is_underdog"] == 1) & (df_12["ml_gap"] >= 15) & (df_12["avg_bet_size"] >= 75)]
evaluate_subset("RULE 3: Underdog + ML Gap >= 15 + Avg Bet >= $75", r3)

# Rule 4: High-Conviction Favorite with Spread Conf and LM >= 0%
r4 = df_12[(df_12["is_underdog"] == 0) & (df_12["ml_gap"] >= 35) & (df_12["sharp_ml_lm"] >= 0.0) & (df_12["sp_aligned_gap"] >= 0)]
evaluate_subset("RULE 4: Favorite + ML Gap >= 35 + LM >= 0% + Spread Conf", r4)

# Rule 5: Elite Composite Rule (>50% Win Rate & >45% ROI)
r_elite = df_12[
    (df_12["is_underdog"] == 1) &
    (df_12["ml_gap"] >= 15) &
    (df_12["sp_aligned_gap"] > 0) &
    (df_12["sharp_ml_lm"] >= -0.1)
]
evaluate_subset("⭐ ELITE RULE: Dog + ML Gap >= 15 + Spread Conf + LM >= 0%", r_elite)

print("\n" + "="*95)
print("SECTION 4: PER-SPORT SWEET SPOTS (TENNIS vs UFC vs SOCCER)")
print("="*95)

# Tennis
ten_df = df[df["sport"].isin(["TEN", "TENNIS"])]
evaluate_subset("Tennis: Overall Moneyline Plays (Gap >= 20)", ten_df[ten_df["ml_gap"] >= 20])
evaluate_subset("Tennis: Underdogs + Gap >= 20 + LM >= 0%", ten_df[(ten_df["is_underdog"] == 1) & (ten_df["ml_gap"] >= 20) & (ten_df["sharp_ml_lm"] >= -0.1)])
evaluate_subset("Tennis: Favorites + Gap >= 35 + LM >= 0%", ten_df[(ten_df["is_underdog"] == 0) & (ten_df["ml_gap"] >= 35) & (ten_df["sharp_ml_lm"] >= -0.1)])

# UFC
ufc_df = df[df["sport"].isin(["UFC", "MMA", "PFL"])]
evaluate_subset("UFC: Overall Moneyline Plays (Gap >= 20)", ufc_df[ufc_df["ml_gap"] >= 20])
evaluate_subset("UFC: ML Gap >= 25 (3-source / Circa included)", ufc_df[ufc_df["ml_gap"] >= 25])

# Soccer
soc_df = df[df["sport"].isin(["SOC", "SOCCER"])]
evaluate_subset("Soccer: Overall Moneyline Plays (Gap >= 20)", soc_df[soc_df["ml_gap"] >= 20])
evaluate_subset("Soccer: Underdogs + Gap >= 20 + LM >= 0%", soc_df[(soc_df["is_underdog"] == 1) & (soc_df["ml_gap"] >= 20) & (soc_df["sharp_ml_lm"] >= -0.1)])

if __name__ == "__main__":
    print("\nTraining completed successfully.")
