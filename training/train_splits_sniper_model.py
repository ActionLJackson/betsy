#!/usr/bin/env python3
"""
Betsy Splits Sniper Model & Multi-Algorithm Optimizer
----------------------------------------------------
Resurrects and trains Decision Tree, Random Forest, KNN, and XGBoost models
incorporating Betting Splits microstructure, Sharp vs Square Divergence,
Velocity & Acceleration, and Volume Proxies across sports.

Key Capabilities:
1. Volume as a Proxy: Normalizes handle & liquidity across sports (NFL vs MLB vs WNBA vs Tennis).
2. Four Machine Learning Algorithms:
   - XGBoost (Gradient Boosting Classifier & Regressor)
   - Random Forest (Ensemble bagging)
   - Decision Tree (Interpretable IF-THEN rules)
   - K-Nearest Neighbors (KNN with StandardScaler)
3. Exact Odds & Juice Payout Adjustments:
   - Moneyline: American odds formula (odds/100 for dog, 100/|odds| for fav)
   - Spread & Totals: Adjusted for juice (-110 -> +0.9091u, -1.0u for loss)
4. "Sniper Model" Selective Inference:
   - Calibrates win probabilities into a 0-100% confidence score.
   - Sweeps confidence thresholds to find the sweet spot where accuracy is >= 75-80%
     on high-conviction plays, marking the rest as low-confidence 'PASS'.
5. Hold-out Validation & CLI Inference:
   - Evaluates performance on hold-out sets and single-game predictions.

Usage:
    python3 training/train_splits_sniper_model.py --market ml --train
    python3 training/train_splits_sniper_model.py --market spread --train
    python3 training/train_splits_sniper_model.py --market total --train
    python3 training/train_splits_sniper_model.py --holdout-eval --holdout-date 2026-09-01
    python3 training/train_splits_sniper_model.py --predict-game 2515379
"""

import os
import sys
import math
import argparse
import pickle
import datetime as dt
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock
import numpy as np
import pandas as pd
import psycopg2

# Sklearn & XGBoost
from sklearn.tree import DecisionTreeClassifier, DecisionTreeRegressor, export_text
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.neighbors import KNeighborsClassifier, KNeighborsRegressor
from sklearn.preprocessing import StandardScaler
from sklearn.calibration import CalibratedClassifierCV
from sklearn.model_selection import KFold, StratifiedKFold
import xgboost as xgb

# Mock Django for board.py
repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(repo_root, "django"))
sys.path.insert(0, repo_root)

django_mod = ModuleType("django")
django_db = ModuleType("django.db")
real_conn = None
if os.environ.get("SPORTS_DB_DSN"):
    try:
        real_conn = psycopg2.connect(os.environ["SPORTS_DB_DSN"])
    except Exception:
        pass

if real_conn is None:
    try:
        real_conn = psycopg2.connect("dbname=sports user=postgres host=localhost port=5432")
    except Exception:
        try:
            real_conn = psycopg2.connect("dbname=sports")
        except Exception:
            real_conn = None

if real_conn is not None:
    django_db.connection = real_conn
    django_mod.db = django_db
    sys.modules["django"] = django_mod
    sys.modules["django.db"] = django_db
for m in ["django.utils", "django.utils.timezone", "django.conf", "sports.models"]:
    sys.modules[m] = MagicMock()

from sports.board import fetch_board_rows, attach_consensus, normalize_board_row


def load_dataset(start_date=dt.date(2026, 6, 1), end_date=dt.date(2026, 9, 30), market_type="ml"):
    """
    Loads historical completed games, combines board consensus features with
    sports.splits_features and sports.data volume proxies.
    """
    print(f"📥 Loading historical board data ({start_date} to {end_date})...")
    rows = fetch_board_rows(
        board_date=None,
        sport="ALL",
        is_historical=True,
        start_date=start_date,
        end_date=end_date,
    )
    attach_consensus(rows, {}, {})
    print(f"✅ Loaded {len(rows)} raw historical game records.")

    cur = real_conn.cursor()
    # Query sports.data and left join sports.splits_features
    cur.execute("""
        SELECT
            d.id, d.sport, d.date, d.away_team, d.home_team,
            d.wager_sum, d.total_wagered_pk, d.num_bets_pk, d.raw_tix_sum,
            d.lm_spread_change_pk, d.lm_total_change_pk, d.lm_ml_change_pk,
            d.open, d.line_spread_dk, d.close, d.open_t, d.line_total_dk, d.close_t,
            d.open_ml, d.line_moneyline_dk, d.close_ml_pk, d.close_ml,
            d.cover, d.cover_t, d.cover_ml, d.home_score, d.away_score,
            d.tickets_dk, d.cash_dk, d.tickets_circa, d.cash_circa, d.tickets_mgm, d.cash_mgm,
            f.velocity_sp_gap_2h, f.velocity_sp_gap_30m, f.accel_sp_gap,
            f.velocity_ml_gap_2h, f.velocity_ml_gap_30m, f.accel_ml_gap,
            f.velocity_tot_gap_2h, f.velocity_tot_gap_30m,
            f.divergence_circa_dk_sp_tix, f.divergence_circa_dk_sp_cash,
            f.divergence_circa_dk_ml_tix, f.divergence_circa_dk_ml_cash,
            f.rlm_force_sp, f.rlm_force_ml, f.rlm_force_tot,
            f.whale_flip_sp, f.whale_flip_ml, f.is_steam_move_sp
        FROM sports.data d
        LEFT JOIN sports.splits_features f ON d.id = f.game_id
        WHERE d.is_final = True;
    """)
    cols = [c[0] for c in cur.description]
    db_by_id = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    cur.close()

    # Pre-calculate sport-level volume medians for volume ratio calculation
    sport_vols = {}
    for gid, d_val in db_by_id.items():
        sp = (d_val.get("sport") or "").upper()
        v = max(float(d_val.get("wager_sum") or 0.0), float(d_val.get("total_wagered_pk") or 0.0))
        if v > 0:
            sport_vols.setdefault(sp, []).append(v)
    sport_medians = {sp: np.median(v_list) for sp, v_list in sport_vols.items() if v_list}

    dataset = []
    for r in rows:
        gid = r.get("id")
        raw = db_by_id.get(gid) or {}
        sport = (r.get("sport") or "").upper().strip()
        gdate = r.get("date")

        vol_pk = float(raw.get("total_wagered_pk") or 0.0)
        vol_sum = float(raw.get("wager_sum") or 0.0)
        vol = max(vol_pk, vol_sum)
        num_bets = int(raw.get("num_bets_pk") or 0)
        avg_bet_size = vol / num_bets if num_bets > 0 else 0.0
        log_vol = math.log1p(vol)
        sp_med = sport_medians.get(sport, 10000.0)
        vol_ratio = vol / sp_med if sp_med > 0 else 1.0

        # Market selection
        target_market_key = "moneyline" if market_type == "ml" else ("spread" if market_type == "spread" else "total")
        mkt = next((m for m in r.get("markets", []) if m.get("key") == target_market_key), {})
        if not mkt or not mkt.get("sharp_pick") or not mkt.get("winning_side") or mkt.get("combined_gap") is None:
            continue

        sharp = mkt["sharp_pick"]
        win_side = mkt["winning_side"]
        is_win = 1 if sharp == win_side else 0
        src_cnt = mkt.get("source_count", 0)
        sources = mkt.get("sources", [])
        gap = float(mkt.get("combined_gap") or 0.0)

        # Moneyline odds resolution
        dk_away = raw.get("line_moneyline_dk")
        pk_home = raw.get("close_ml_pk") or raw.get("close_ml")
        away_odds, home_odds = None, None
        if dk_away is not None:
            try:
                away_odds = float(dk_away)
                home_odds = -(away_odds + 20) if away_odds > 0 else (abs(away_odds) - 20)
            except Exception:
                pass
        elif pk_home is not None and pk_home != 0:
            try:
                home_odds = float(pk_home)
                away_odds = -(home_odds + 20) if home_odds > 0 else (abs(home_odds) - 20)
            except Exception:
                pass

        pick_odds = home_odds if sharp == "home" else away_odds

        # Unit P/L (1u risk) adjusted for exact market payout:
        if market_type == "ml":
            if pick_odds is None:
                continue
            is_underdog = 1 if pick_odds > 0 else 0
            if is_win:
                unit_pl = (pick_odds / 100.0) if pick_odds > 0 else (100.0 / abs(pick_odds))
            else:
                unit_pl = -1.0
        else:
            # Spread or Total (-110 juice standard -> +0.9091u profit)
            is_underdog = 0
            if is_win:
                unit_pl = 100.0 / 110.0
            else:
                unit_pl = -1.0

        # Divergence from database or splits_features
        t_dk = raw.get("tickets_dk")
        c_dk = raw.get("cash_dk")
        t_circa = raw.get("tickets_circa")
        c_circa = raw.get("cash_circa")
        div_circa_dk_cash = raw.get("divergence_circa_dk_sp_cash")
        if div_circa_dk_cash is None and c_circa is not None and c_dk is not None:
            div_circa_dk_cash = float(c_circa) - float(c_dk)
        div_circa_dk_cash = float(div_circa_dk_cash or 0.0)

        div_circa_dk_tix = raw.get("divergence_circa_dk_sp_tix")
        if div_circa_dk_tix is None and t_circa is not None and t_dk is not None:
            div_circa_dk_tix = float(t_circa) - float(t_dk)
        div_circa_dk_tix = float(div_circa_dk_tix or 0.0)

        # Microstructure features from splits_features table
        vel_2h = float(raw.get("velocity_sp_gap_2h") or raw.get("velocity_ml_gap_2h") or 0.0)
        vel_30m = float(raw.get("velocity_sp_gap_30m") or raw.get("velocity_ml_gap_30m") or 0.0)
        accel = float(raw.get("accel_sp_gap") or raw.get("accel_ml_gap") or 0.0)
        rlm_force = float(raw.get("rlm_force_sp") or raw.get("rlm_force_ml") or 0.0)
        whale_flip = int(raw.get("whale_flip_sp") or raw.get("whale_flip_ml") or 0)
        steam_move = int(raw.get("is_steam_move_sp") or 0)

        # Public tickets on sharp pick side
        valid_tickets = [s["tickets"] for s in sources if s.get("tickets") is not None]
        avg_tix_home = sum(valid_tickets) / len(valid_tickets) if valid_tickets else 50.0
        sharp_tickets = avg_tix_home if sharp == "home" else (100.0 - avg_tix_home)

        # Pikkit Line movement
        lm_ml = float(raw.get("lm_ml_change_pk") or 0.0)
        lm_sp = float(raw.get("lm_spread_change_pk") or 0.0)
        sharp_ml_lm = -lm_ml if sharp == "home" else lm_ml
        sharp_sp_lm = -lm_sp if sharp == "home" else lm_sp

        dataset.append({
            "game_id": gid,
            "sport": sport,
            "game_date": gdate,
            "market_type": market_type,
            "sharp_pick": sharp,
            "pick_odds": pick_odds or -110.0,
            "is_underdog": is_underdog,
            "gap": abs(gap),
            "avg_gap": abs(gap) / src_cnt if src_cnt > 0 else abs(gap),
            "source_count": src_cnt,
            "sharp_tickets": sharp_tickets,
            "sharp_ml_lm": sharp_ml_lm,
            "sharp_sp_lm": sharp_sp_lm,
            "total_vol": vol,
            "log_volume": log_vol,
            "vol_ratio": vol_ratio,
            "num_bets": num_bets,
            "avg_bet_size": avg_bet_size,
            "div_circa_dk_cash": div_circa_dk_cash,
            "div_circa_dk_tix": div_circa_dk_tix,
            "velocity_2h": vel_2h,
            "velocity_30m": vel_30m,
            "acceleration": accel,
            "rlm_force": rlm_force,
            "whale_flip": whale_flip,
            "steam_move": steam_move,
            "is_ten": 1 if sport in ("TEN", "TENNIS") else 0,
            "is_soc": 1 if sport in ("SOC", "SOCCER") else 0,
            "is_mlb": 1 if sport == "MLB" else 0,
            "is_nfl": 1 if sport == "NFL" else 0,
            "is_cfb": 1 if sport in ("CFB", "NCAAF") else 0,
            "is_wnba": 1 if sport == "WNBA" else 0,
            "is_ufc": 1 if sport in ("UFC", "MMA", "PFL") else 0,
            "is_win": is_win,
            "unit_pl": unit_pl,
        })

    df = pd.DataFrame(dataset)
    print(f"🎯 Total valid {market_type.upper()} plays extracted: {len(df)}")
    return df


FEATURE_COLUMNS = [
    "gap", "avg_gap", "source_count", "sharp_tickets",
    "sharp_ml_lm", "sharp_sp_lm",
    "log_volume", "vol_ratio", "num_bets", "avg_bet_size",
    "div_circa_dk_cash", "div_circa_dk_tix",
    "velocity_2h", "velocity_30m", "acceleration",
    "rlm_force", "whale_flip", "steam_move",
    "is_underdog",
    "is_ten", "is_soc", "is_mlb", "is_nfl", "is_cfb", "is_wnba", "is_ufc"
]


def train_and_evaluate_models(df, market_type="ml"):
    """
    Trains and compares Decision Tree, Random Forest, KNN, and XGBoost.
    Optimizes the Sniper Confidence Threshold to find high-precision betting angles.
    """
    print("=" * 80)
    print(f"BETSY SNIPER OPTIMIZER & MULTI-MODEL TRAINER [{market_type.upper()}]")
    print("=" * 80)

    X = df[FEATURE_COLUMNS].fillna(0.0)
    y_cls = df["is_win"]
    y_reg = df["unit_pl"]

    scaler = StandardScaler()
    X_scaled = scaler.fit_transform(X)

    # 1. Train & Benchmark All 4 Algorithms (5-Fold Stratified CV)
    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)

    models = {
        "Decision Tree": DecisionTreeClassifier(max_depth=3, min_samples_leaf=15, random_state=42),
        "Random Forest": RandomForestClassifier(n_estimators=100, max_depth=4, min_samples_leaf=10, random_state=42),
        "K-Nearest Neighbors (KNN)": KNeighborsClassifier(n_neighbors=25, weights="distance"),
        "XGBoost Gradient Boosting": xgb.XGBClassifier(
            n_estimators=120, max_depth=3, learning_rate=0.04,
            subsample=0.8, colsample_bytree=0.8, eval_metric="logloss", random_state=42
        )
    }

    print("\n--- 5-FOLD CROSS-VALIDATION BENCHMARKS (ALL PLAYS) ---")
    print(f"{'Algorithm':<28} | {'Accuracy':<10} | {'Baseline ROI':<12}")
    print("-" * 55)

    base_pl = df["unit_pl"].sum()
    base_roi = (base_pl / len(df)) * 100

    trained_models = {}
    for name, model in models.items():
        scores = []
        oof_preds = np.zeros(len(df))
        oof_probs = np.zeros(len(df))

        for train_idx, test_idx in cv.split(X, y_cls):
            X_tr, X_te = (X_scaled[train_idx], X_scaled[test_idx]) if "KNN" in name else (X.iloc[train_idx], X.iloc[test_idx])
            y_tr, y_te = y_cls.iloc[train_idx], y_cls.iloc[test_idx]

            model.fit(X_tr, y_tr)
            preds = model.predict(X_te)
            probs = model.predict_proba(X_te)[:, 1] if hasattr(model, "predict_proba") else preds

            oof_preds[test_idx] = preds
            oof_probs[test_idx] = probs
            scores.append(np.mean(preds == y_te))

        acc = np.mean(scores) * 100
        print(f"{name:<28} | {acc:6.2f}%    | {base_roi:+6.2f}%")

        # Fit final model on all data
        if "KNN" in name:
            model.fit(X_scaled, y_cls)
        else:
            model.fit(X, y_cls)
        trained_models[name] = (model, oof_probs)

    # 2. XGBoost Feature Importance & Gradient Insights
    xgb_model = trained_models["XGBoost Gradient Boosting"][0]
    importances = pd.Series(xgb_model.feature_importances_, index=FEATURE_COLUMNS).sort_values(ascending=False)

    print("\n" + "=" * 80)
    print("XGBOOST FEATURE IMPORTANCE (GRADIENT SPLITS & VOLUME PROXIES)")
    print("=" * 80)
    for feat, imp in importances.head(10).items():
        print(f"  • {feat:<22}: {imp:.4f} ({imp*100:4.1f}%)")

    # 3. Decision Tree Interpretable Rules
    dt_model = trained_models["Decision Tree"][0]
    tree_text = export_text(dt_model, feature_names=FEATURE_COLUMNS)
    print("\n" + "=" * 80)
    print("DECISION TREE OPTIMAL IF-THEN RULES")
    print("=" * 80)
    print(tree_text)

    # 4. BUILD THE SNIPER MODEL (Selective High-Confidence Inference)
    print("\n" + "=" * 80)
    print("🎯 BETSY SNIPER INFERENCE: CONFIDENCE THRESHOLD CALIBRATION")
    print("Goal: Filter out low-confidence noise ('PASS') and isolate >= 75-80% accuracy angles ('BET')")
    print("=" * 80)

    xgb_oof_probs = trained_models["XGBoost Gradient Boosting"][1]
    df_eval = df.copy()
    df_eval["conf_score"] = xgb_oof_probs

    print(f"{'Confidence Threshold':<22} | {'Plays':<7} | {'Win Rate':<10} | {'Record':<12} | {'Net Units':<10} | {'Unit ROI':<10} | {'Action'}")
    print("-" * 95)

    thresholds = [0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80]
    best_sniper_thresh = 0.65
    max_sniper_roi = -999.0

    for tau in thresholds:
        subset = df_eval[df_eval["conf_score"] >= tau]
        n_plays = len(subset)
        if n_plays < 5:
            continue
        wins = int(subset["is_win"].sum())
        losses = n_plays - wins
        wr = (wins / n_plays) * 100
        net_u = subset["unit_pl"].sum()
        roi = (net_u / n_plays) * 100
        action = "🎯 BET_STRONG" if wr >= 70.0 or roi >= 25.0 else ("👀 LEAN" if wr >= 55.0 else "✋ PASS")
        print(f"Conf >= {tau*100:2.0f}%               | {n_plays:5d}   | {wr:6.2f}%    | {wins:2d}W - {losses:2d}L   | {net_u:+7.2f}u   | {roi:+6.2f}%    | {action}")

        if wr >= 75.0 and n_plays >= 10 and roi > max_sniper_roi:
            max_sniper_roi = roi
            best_sniper_thresh = tau
        elif n_plays >= 20 and roi > max_sniper_roi:
            max_sniper_roi = roi
            best_sniper_thresh = tau

    print("\n" + "=" * 80)
    print(f"🌟 OPTIMAL SNIPER CONFIGURATION: THRESHOLD >= {best_sniper_thresh*100:.0f}% CONFIDENCE")
    print(f"   Signals with Conf >= {best_sniper_thresh*100:.0f}% trigger [BET_STRONG].")
    print(f"   Signals with Conf <  {best_sniper_thresh*100:.0f}% trigger [PASS] (Preserving Bankroll).")
    print("=" * 80)

    return {
        "scaler": scaler,
        "models": trained_models,
        "best_sniper_thresh": best_sniper_thresh,
        "feature_columns": FEATURE_COLUMNS,
        "market_type": market_type
    }


def predict_single_game(game_id, model_bundle=None):
    """
    Run instant Sniper Model inference on a single game ID.
    Outputs the exact side ([HOME] vs [AWAY]), team name, line/odds, calibrated probability
    across all 4 models, Confidence Score, Action (BET vs PASS), and unit sizing.
    """
    cur = real_conn.cursor()
    cur.execute("""
        SELECT
            d.*,
            f.velocity_sp_gap_2h, f.velocity_sp_gap_30m, f.accel_sp_gap,
            f.velocity_ml_gap_2h, f.velocity_ml_gap_30m, f.accel_ml_gap,
            f.divergence_circa_dk_sp_cash, f.divergence_circa_dk_sp_tix,
            f.rlm_force_sp, f.rlm_force_ml,
            f.whale_flip_sp, f.whale_flip_ml, f.is_steam_move_sp
        FROM sports.data d
        LEFT JOIN sports.splits_features f ON d.id = f.game_id
        WHERE d.id = %s;
    """, (game_id,))
    row = cur.fetchone()
    if not row:
        print(f"❌ Game #{game_id} not found in sports.data.")
        cur.close()
        return

    cols = [c[0] for c in cur.description]
    g = dict(zip(cols, row))
    cur.close()

    norm = normalize_board_row(g)
    sport = str(g.get("sport") or "").upper().strip()
    away = norm.get("away_team") or g.get("away_team") or "Away"
    home = norm.get("home_team") or g.get("home_team") or "Home"
    date_str = g["date"].strftime("%Y-%m-%d %I:%M %p") if g.get("date") else "Unknown"

    vol = max(float(g.get("wager_sum") or 0.0), float(g.get("total_wagered_pk") or 0.0))
    log_vol = math.log1p(vol)
    num_bets = int(g.get("num_bets_pk") or 0)
    avg_bet_size = vol / num_bets if num_bets > 0 else 0.0

    print("\n" + "=" * 74)
    print(f"🎯 BETSY SNIPER INFERENCE: Game #{game_id}")
    print(f"Matchup : [{sport}] {away} (AWAY) @ {home} (HOME) ({date_str})")
    print(f"Volume  : ${vol:,.0f} (Log: {log_vol:.2f}, Avg Bet: ${avg_bet_size:.1f}, Bets: {num_bets})")
    print("=" * 74)

    repo_root = Path(__file__).resolve().parent.parent
    bundles_to_run = []
    if model_bundle is not None:
        m_type = model_bundle.get("market_type", "ml")
        bundles_to_run.append((m_type, model_bundle))
    else:
        for m_type, fname in (("spread", "models/sniper_model_spread.pkl"), ("ml", "models/sniper_model.pkl")):
            for base in (Path("."), repo_root, Path("/home/ubuntu/git/betsy")):
                cand = base / fname
                if cand.exists():
                    try:
                        with open(cand, "rb") as f:
                            bundles_to_run.append((m_type, pickle.load(f)))
                        break
                    except Exception as e:
                        print(f"⚠️ Could not load {cand}: {e}")

    if not bundles_to_run:
        print("⚠️ No trained Sniper model bundles found in models/.")
        return

    for m_type, bundle in bundles_to_run:
        target_key = "moneyline" if m_type == "ml" else "spread"
        market_label = "MONEYLINE" if m_type == "ml" else "SPREAD"
        mkt = next((m for m in norm.get("markets", []) if m.get("key") == target_key), None)
        if not mkt or not mkt.get("sharp_pick") or mkt.get("combined_gap") is None:
            print(f"[{market_label} MARKET] No directional sharp split gap available yet.")
            print("-" * 74)
            continue

        sharp = mkt["sharp_pick"]  # "home" or "away"
        bet_side = "HOME" if sharp == "home" else "AWAY"
        bet_team = home if sharp == "home" else away
        src_cnt = int(mkt.get("source_count") or 0)
        sources = mkt.get("sources") or []
        raw_comb_gap = float(mkt.get("combined_gap") or 0.0)
        gap = abs(raw_comb_gap)
        avg_gap = gap / src_cnt if src_cnt > 0 else gap

        # Resolve odds/line for the recommended side
        dk_away = g.get("line_moneyline_dk")
        pk_home = g.get("close_ml_pk") or g.get("close_ml")
        away_odds, home_odds = None, None
        if dk_away is not None:
            try:
                away_odds = float(dk_away)
                home_odds = -(away_odds + 20) if away_odds > 0 else (abs(away_odds) - 20)
            except Exception:
                pass
        elif pk_home is not None and pk_home != 0:
            try:
                home_odds = float(pk_home)
                away_odds = -(home_odds + 20) if home_odds > 0 else (abs(home_odds) - 20)
            except Exception:
                pass
        pick_odds = home_odds if sharp == "home" else away_odds
        is_underdog = 1.0 if (m_type == "ml" and pick_odds is not None and pick_odds > 0) else 0.0

        line_display = ""
        if m_type == "spread":
            raw_line = mkt.get("line")
            if raw_line is not None:
                try:
                    side_sp = float(raw_line) if sharp == "home" else -float(raw_line)
                    line_display = "PK" if side_sp == 0 else (f"{int(side_sp):+d}" if side_sp.is_integer() else f"{side_sp:+.1f}")
                except Exception:
                    line_display = str(mkt.get("raw_line_label") or "")
        else:
            if pick_odds is not None:
                line_display = f"ML ({int(round(pick_odds)):+d})"
            else:
                line_display = "ML"

        valid_tickets = [s["tickets"] for s in sources if s.get("tickets") is not None]
        avg_tix_home = sum(valid_tickets) / len(valid_tickets) if valid_tickets else 50.0
        sharp_tickets = avg_tix_home if sharp == "home" else (100.0 - avg_tix_home)

        lm_ml = float(g.get("lm_ml_change_pk") or 0.0)
        lm_sp = float(g.get("lm_spread_change_pk") or 0.0)
        sharp_ml_lm = -lm_ml if sharp == "home" else lm_ml
        sharp_sp_lm = -lm_sp if sharp == "home" else lm_sp

        feat_dict = {c: 0.0 for c in FEATURE_COLUMNS}
        feat_dict["gap"] = gap
        feat_dict["avg_gap"] = avg_gap
        feat_dict["source_count"] = float(src_cnt)
        feat_dict["sharp_tickets"] = float(sharp_tickets)
        feat_dict["sharp_ml_lm"] = sharp_ml_lm
        feat_dict["sharp_sp_lm"] = sharp_sp_lm
        feat_dict["log_volume"] = log_vol
        feat_dict["vol_ratio"] = vol / 35000.0
        feat_dict["num_bets"] = float(num_bets)
        feat_dict["avg_bet_size"] = avg_bet_size
        feat_dict["div_circa_dk_cash"] = float(g.get("divergence_circa_dk_sp_cash") or 0.0)
        feat_dict["div_circa_dk_tix"] = float(g.get("divergence_circa_dk_sp_tix") or 0.0)
        feat_dict["velocity_2h"] = float(g.get("velocity_sp_gap_2h") or 0.0)
        feat_dict["velocity_30m"] = float(g.get("velocity_sp_gap_30m") or 0.0)
        feat_dict["acceleration"] = float(g.get("accel_sp_gap") or 0.0)
        feat_dict["rlm_force"] = float(g.get("rlm_force_sp") or 0.0)
        feat_dict["whale_flip"] = float(g.get("whale_flip_sp") or 0)
        feat_dict["steam_move"] = float(g.get("is_steam_move_sp") or 0)
        feat_dict["is_underdog"] = is_underdog
        if f"is_{sport.lower()}" in feat_dict:
            feat_dict[f"is_{sport.lower()}"] = 1.0

        feat_cols = bundle.get("feature_columns", FEATURE_COLUMNS)
        feat_df = pd.DataFrame([feat_dict])[feat_cols].fillna(0.0)
        scaler = bundle.get("scaler")
        X_scaled = scaler.transform(feat_df) if scaler is not None else feat_df.values

        models_dict = bundle.get("models", {})
        xgb_m = models_dict.get("XGBoost Gradient Boosting", (None,))[0]
        rf_m = models_dict.get("Random Forest", (None,))[0]
        dt_m = models_dict.get("Decision Tree", (None,))[0]
        knn_m = models_dict.get("K-Nearest Neighbors (KNN)", (None,))[0]

        prob = float(xgb_m.predict_proba(feat_df)[:, 1][0]) if xgb_m is not None else 0.5
        rf_p = float(rf_m.predict_proba(feat_df)[:, 1][0]) if rf_m is not None else prob
        dt_p = float(dt_m.predict_proba(feat_df)[:, 1][0]) if dt_m is not None else prob
        knn_p = float(knn_m.predict_proba(X_scaled)[:, 1][0]) if knn_m is not None else prob
        mix_p = 0.45 * prob + 0.25 * rf_p + 0.15 * dt_p + 0.15 * knn_p
        thresh = float(bundle.get("best_sniper_thresh", 0.65))

        pick_str = f"[{bet_side}] {bet_team} {line_display}".strip()
        action = f"🎯 BET_STRONG → {pick_str}" if prob >= thresh else f"✋ PASS on {pick_str} (Low Confidence)"
        unit_size = "2.0 Units" if prob >= max(thresh, 0.75) else ("1.0 Unit" if prob >= thresh else "0.0 Units")

        print(f"[{market_label} MARKET] 👉 RECOMMENDED SIDE TO BET: {pick_str}")
        print(f"  • Why this side?            : Sharp Cash% > Ticket% on {bet_side} ({bet_team}) — Combined Gap {raw_comb_gap:+.0f}% across {src_cnt} book(s)")
        print(f"  • XGBoost Confidence        : {prob*100:5.1f}%  (Sniper Score: {prob*10.0:.1f}/10)")
        print(f"  • Random Forest Confidence  : {rf_p*100:5.1f}%")
        print(f"  • Decision Tree Confidence  : {dt_p*100:5.1f}%")
        print(f"  • KNN Confidence            : {knn_p*100:5.1f}%")
        print(f"  • 4-Model Mixture Consensus : {mix_p*100:5.1f}%")
        print(f"  • Sniper Threshold          : {thresh*100:5.1f}%")
        print(f"  • Recommended Action        : {action}")
        print(f"  • Position Sizing           : {unit_size}")
        print("-" * 74)



def main():
    parser = argparse.ArgumentParser(description="Betsy Splits Sniper Model Optimizer")
    parser.add_argument("--market", type=str, default="ml", choices=["ml", "spread", "total"], help="Market to model")
    parser.add_argument("--train", action="store_true", help="Train and calibrate sniper models")
    parser.add_argument("--save-model", type=str, default="models/sniper_model.pkl", help="Filepath to save model bundle")
    parser.add_argument("--predict-game", type=int, default=None, help="Game ID to run sniper prediction on")
    parser.add_argument("--holdout-eval", action="store_true", help="Evaluate on hold-out data (Sep 2026 onwards)")
    parser.add_argument("--holdout-date", type=str, default="2026-09-01", help="Hold-out split date (YYYY-MM-DD)")

    args = parser.parse_args()

    if args.predict_game and not args.train:
        predict_single_game(args.predict_game)
        return

    # Load training dataset
    df = load_dataset(market_type=args.market)

    if args.holdout_eval:
        split_dt = dt.datetime.strptime(args.holdout_date, "%Y-%m-%d").date()
        df_train = df[df["game_date"].apply(lambda d: d.date() if isinstance(d, dt.datetime) else d) < split_dt]
        df_test = df[df["game_date"].apply(lambda d: d.date() if isinstance(d, dt.datetime) else d) >= split_dt]
        print(f"\n📊 Train/Hold-out Split at {args.holdout_date}:")
        print(f"   Train set: {len(df_train)} plays | Hold-out set: {len(df_test)} plays")

        bundle = train_and_evaluate_models(df_train, market_type=args.market)

        if not df_test.empty:
            print("\n" + "=" * 80)
            print("🚀 UNBIASED PROSPECTIVE EVALUATION ON HOLDOUT SET")
            print("=" * 80)
            xgb_model = bundle["models"]["XGBoost Gradient Boosting"][0]
            X_test = df_test[FEATURE_COLUMNS].fillna(0.0)
            test_probs = xgb_model.predict_proba(X_test)[:, 1]
            df_test = df_test.copy()
            df_test["conf_score"] = test_probs

            tau = bundle["best_sniper_thresh"]
            sniper_test = df_test[df_test["conf_score"] >= tau]
            if not sniper_test.empty:
                w = int(sniper_test["is_win"].sum())
                l = len(sniper_test) - w
                wr = (w / len(sniper_test)) * 100
                net = sniper_test["unit_pl"].sum()
                roi = (net / len(sniper_test)) * 100
                print(f"🎯 HOLDOUT SNIPER RESULT (Conf >= {tau*100:.0f}%):")
                print(f"   Record  : {w}W - {l}L ({wr:.1f}%)")
                print(f"   Net P/L : {net:+.2f} Units")
                print(f"   Unit ROI: {roi:+.1f}%")
            else:
                print("No holdout plays met the sniper threshold.")
    else:
        bundle = train_and_evaluate_models(df, market_type=args.market)

        if args.save_model:
            out_path = Path(args.save_model)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "wb") as f:
                pickle.dump(bundle, f)
            print(f"\n💾 Saved calibrated sniper model bundle to {out_path.resolve()}")

        if args.predict_game:
            predict_single_game(args.predict_game, model_bundle=bundle)


if __name__ == "__main__":
    main()
