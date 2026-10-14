#!/usr/bin/env python3
"""
Betsy Splits Sniper ML Mixture Engine for Django Web App (Beta Redesign).
Loads calibrated models/sniper_model.pkl (Moneyline) and models/sniper_model_spread.pkl (Spread)
trained by training/train_splits_sniper_model.py and runs fast batch + single-game inference
across all 4 algorithms (XGBoost, Random Forest, Decision Tree, KNN).
"""

import io
import math
import pickle
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from django.db import connection

warnings.filterwarnings("ignore", category=UserWarning)
try:
    from sklearn.exceptions import InconsistentVersionWarning
    warnings.filterwarnings("ignore", category=InconsistentVersionWarning)
except Exception:
    pass

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PRIMARY_REPO_MODELS = Path("/home/ubuntu/git/betsy/models")
LOCAL_MODELS = REPO_ROOT / "models"

FEATURE_COLUMNS = [
    "gap", "avg_gap", "source_count", "sharp_tickets",
    "sharp_ml_lm", "sharp_sp_lm",
    "log_volume", "vol_ratio", "num_bets", "avg_bet_size",
    "div_circa_dk_cash", "div_circa_dk_tix",
    "velocity_2h", "velocity_30m", "acceleration",
    "rlm_force", "whale_flip", "steam_move",
    "is_underdog",
    "is_ten", "is_soc", "is_mlb", "is_nfl", "is_cfb", "is_wnba", "is_ufc",
]

_MODEL_CACHE = {}

DEFAULT_SPORT_MEDIANS = {
    "NFL": 180000.0,
    "CFB": 65000.0,
    "NBA": 85000.0,
    "MLB": 55000.0,
    "NHL": 35000.0,
    "WNBA": 25000.0,
    "TEN": 12000.0,
    "SOC": 18000.0,
    "UFC": 40000.0,
}


def _find_model_file(filename):
    for base in (LOCAL_MODELS, PRIMARY_REPO_MODELS, Path("/Users/joe/git/betsy/models")):
        candidate = base / filename
        if candidate.is_file():
            return candidate
    return None


def get_sniper_bundle(market_type="ml"):
    """Load and cache the trained Sniper model bundle for 'ml' or 'spread'."""
    key = "spread" if market_type in ("spread", "total") else "ml"
    if key in _MODEL_CACHE:
        return _MODEL_CACHE[key]

    filename = "sniper_model_spread.pkl" if key == "spread" else "sniper_model.pkl"
    path = _find_model_file(filename)
    if not path:
        _MODEL_CACHE[key] = None
        return None

    try:
        with open(path, "rb") as fh:
            bundle = pickle.load(fh)
        _MODEL_CACHE[key] = bundle
        return bundle
    except Exception as exc:
        print(f"[sniper] Could not load {path}: {exc}")
        _MODEL_CACHE[key] = None
        return None


def _build_feature_row(raw, market_dict, market_type="ml"):
    sport = str(raw.get("sport") or "").upper().strip()
    vol_pk = float(raw.get("total_wagered_pk") or 0.0)
    vol_sum = float(raw.get("wager_sum") or 0.0)
    vol = max(vol_pk, vol_sum)
    num_bets = int(raw.get("num_bets_pk") or 0)
    avg_bet_size = vol / num_bets if num_bets > 0 else 0.0
    log_vol = math.log1p(vol)
    sp_med = DEFAULT_SPORT_MEDIANS.get(sport, 25000.0)
    vol_ratio = vol / sp_med if sp_med > 0 else 1.0

    sharp = (market_dict or {}).get("sharp_pick") or "home"
    src_cnt = int((market_dict or {}).get("source_count") or 0)
    sources = (market_dict or {}).get("sources") or []
    gap = abs(float((market_dict or {}).get("combined_gap") or 0.0))
    avg_gap = gap / src_cnt if src_cnt > 0 else gap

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
    is_underdog = 1.0 if (market_type == "ml" and pick_odds is not None and pick_odds > 0) else 0.0

    t_dk = raw.get("tickets_dk")
    c_dk = raw.get("cash_dk")
    t_circa = raw.get("tickets_circa")
    c_circa = raw.get("cash_circa")

    div_circa_dk_cash = raw.get("divergence_circa_dk_sp_cash")
    if div_circa_dk_cash is None and c_circa is not None and c_dk is not None:
        try:
            div_circa_dk_cash = float(c_circa) - float(c_dk)
        except Exception:
            div_circa_dk_cash = 0.0
    div_circa_dk_cash = float(div_circa_dk_cash or 0.0)

    div_circa_dk_tix = raw.get("divergence_circa_dk_sp_tix")
    if div_circa_dk_tix is None and t_circa is not None and t_dk is not None:
        try:
            div_circa_dk_tix = float(t_circa) - float(t_dk)
        except Exception:
            div_circa_dk_tix = 0.0
    div_circa_dk_tix = float(div_circa_dk_tix or 0.0)

    vel_2h = float(raw.get("velocity_sp_gap_2h") or raw.get("velocity_ml_gap_2h") or 0.0)
    vel_30m = float(raw.get("velocity_sp_gap_30m") or raw.get("velocity_ml_gap_30m") or 0.0)
    accel = float(raw.get("accel_sp_gap") or raw.get("accel_ml_gap") or 0.0)
    rlm_force = float(raw.get("rlm_force_sp") or raw.get("rlm_force_ml") or 0.0)
    whale_flip = float(raw.get("whale_flip_sp") or raw.get("whale_flip_ml") or 0)
    steam_move = float(raw.get("is_steam_move_sp") or 0)

    valid_tickets = [s["tickets"] for s in sources if isinstance(s, dict) and s.get("tickets") is not None]
    avg_tix_home = sum(valid_tickets) / len(valid_tickets) if valid_tickets else 50.0
    sharp_tickets = avg_tix_home if sharp == "home" else (100.0 - avg_tix_home)

    lm_ml = float(raw.get("lm_ml_change_pk") or 0.0)
    lm_sp = float(raw.get("lm_spread_change_pk") or 0.0)
    sharp_ml_lm = -lm_ml if sharp == "home" else lm_ml
    sharp_sp_lm = -lm_sp if sharp == "home" else lm_sp

    return {
        "gap": gap,
        "avg_gap": avg_gap,
        "source_count": float(src_cnt),
        "sharp_tickets": float(sharp_tickets),
        "sharp_ml_lm": sharp_ml_lm,
        "sharp_sp_lm": sharp_sp_lm,
        "log_volume": log_vol,
        "vol_ratio": vol_ratio,
        "num_bets": float(num_bets),
        "avg_bet_size": avg_bet_size,
        "div_circa_dk_cash": div_circa_dk_cash,
        "div_circa_dk_tix": div_circa_dk_tix,
        "velocity_2h": vel_2h,
        "velocity_30m": vel_30m,
        "acceleration": accel,
        "rlm_force": rlm_force,
        "whale_flip": whale_flip,
        "steam_move": steam_move,
        "is_underdog": is_underdog,
        "is_ten": 1.0 if sport in ("TEN", "TENNIS") else 0.0,
        "is_soc": 1.0 if sport in ("SOC", "SOCCER") else 0.0,
        "is_mlb": 1.0 if sport == "MLB" else 0.0,
        "is_nfl": 1.0 if sport == "NFL" else 0.0,
        "is_cfb": 1.0 if sport in ("CFB", "NCAAF") else 0.0,
        "is_wnba": 1.0 if sport == "WNBA" else 0.0,
        "is_ufc": 1.0 if sport in ("UFC", "MMA", "PFL") else 0.0,
        "_vol": vol,
        "_pick_odds": pick_odds,
    }


def _fetch_raw_features_for_ids(game_ids):
    if not game_ids:
        return {}
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT
                    d.*,
                    f.velocity_sp_gap_2h, f.velocity_sp_gap_30m, f.accel_sp_gap,
                    f.velocity_ml_gap_2h, f.velocity_ml_gap_30m, f.accel_ml_gap,
                    f.divergence_circa_dk_sp_cash, f.divergence_circa_dk_sp_tix,
                    f.rlm_force_sp, f.rlm_force_ml,
                    f.whale_flip_sp, f.whale_flip_ml, f.is_steam_move_sp
                FROM sports.data d
                LEFT JOIN sports.splits_features f ON d.id = f.game_id
                WHERE d.id = ANY(%s);
                """,
                [list(game_ids)],
            )
            cols = [c[0] for c in cur.description]
            return {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    except Exception as exc:
        print(f"[sniper] DB feature query warning: {exc}")
        return {}


def _format_sniper_result(
    xgb_prob,
    rf_prob,
    dt_prob,
    knn_prob,
    thresh,
    market_dict,
    market_type,
    feat_row=None,
    away_team=None,
    home_team=None,
):
    ensemble_prob = 0.45 * xgb_prob + 0.25 * rf_prob + 0.15 * dt_prob + 0.15 * knn_prob
    primary_prob = xgb_prob
    score_10 = round(primary_prob * 10.0, 1)
    ensemble_score_10 = round(ensemble_prob * 10.0, 1)

    sharp_side = ((market_dict or {}).get("sharp_pick") or "").lower().strip()
    if sharp_side in ("away", "road"):
        bet_side = "AWAY"
        bet_team = away_team or (market_dict or {}).get("sharp_pick_label") or "Away"
    elif sharp_side == "home":
        bet_side = "HOME"
        bet_team = home_team or (market_dict or {}).get("sharp_pick_label") or "Home"
    else:
        bet_side = sharp_side.upper() if sharp_side else ""
        bet_team = (market_dict or {}).get("sharp_pick_label") or "-"

    # Compute side-oriented line/odds string
    bet_line = ""
    raw_line = (market_dict or {}).get("line")
    if market_type == "spread":
        if raw_line is not None:
            try:
                f_line = float(raw_line)
                side_sp = f_line if bet_side == "HOME" else -f_line
                if side_sp == 0:
                    bet_line = "PK"
                elif side_sp.is_integer():
                    bet_line = f"{int(side_sp):+d}"
                else:
                    bet_line = f"{side_sp:+.1f}"
            except Exception:
                bet_line = str((market_dict or {}).get("raw_line_label") or "")
    elif market_type == "ml":
        pick_odds = (feat_row or {}).get("_pick_odds")
        if pick_odds is not None:
            try:
                bet_line = f"ML ({int(round(float(pick_odds))):+d})"
            except Exception:
                bet_line = "ML"
        else:
            bet_line = "ML"

    if bet_side in ("HOME", "AWAY"):
        pick_display = f"[{bet_side}] {bet_team}" + (f" {bet_line}" if bet_line else "")
    else:
        pick_display = f"{bet_team} {bet_line}".strip() or "-"
    pick_label = pick_display

    comb_gap = (market_dict or {}).get("combined_gap")
    src_cnt = int((market_dict or {}).get("source_count") or 0)
    if comb_gap is not None and bet_side:
        side_reason = (
            f"Sharp Cash% > Ticket% on {bet_side} ({bet_team}) — "
            f"Combined Gap {float(comb_gap):+.0f}% across {src_cnt} book(s)"
        )
    else:
        side_reason = ""

    if primary_prob >= max(thresh, 0.75):
        tier = "strong"
        action_label = "🎯 BET STRONG"
        short_badge = f"🎯 {pick_display} · {primary_prob * 100:.0f}% (2u)"
        badge_class = "sniper-chip-strong"
        unit_size = 2.0
        unit_label = "2.0u"
    elif primary_prob >= thresh:
        tier = "bet"
        action_label = "🎯 SNIPER BET"
        short_badge = f"🎯 {pick_display} · {primary_prob * 100:.0f}% (1u)"
        badge_class = "sniper-chip-strong"
        unit_size = 1.0
        unit_label = "1.0u"
    elif primary_prob >= (thresh - 0.08):
        tier = "lean"
        action_label = "👀 SNIPER LEAN"
        short_badge = f"👀 {pick_display} · {primary_prob * 100:.0f}%"
        badge_class = "sniper-chip-lean"
        unit_size = 0.5
        unit_label = "0.5u"
    else:
        tier = "pass"
        action_label = "✋ PASS"
        short_badge = f"PASS ({pick_display} · {primary_prob * 100:.0f}%)"
        badge_class = "sniper-chip-pass"
        unit_size = 0.0
        unit_label = "0.0u"

    is_qualifying = primary_prob >= thresh
    is_win = bool((market_dict or {}).get("is_win")) if is_qualifying else False
    is_loss = bool((market_dict or {}).get("is_loss")) if is_qualifying else False
    market_label = "Moneyline" if market_type == "ml" else "Spread"
    prob_pct_num = round(primary_prob * 100.0, 1)
    thresh_pct_num = int(round(thresh * 100.0))

    # Extract per-source gaps (oriented toward the recommended bet_side)
    sources_list = (market_dict or {}).get("sources") or []
    dk_src = next((s for s in sources_list if s.get("key") == "dk"), None)
    ci_src = next((s for s in sources_list if s.get("key") == "circa"), None)
    pk_src = next((s for s in sources_list if s.get("key") == "pikkit"), None)
    sign_mult = 1.0 if bet_side == "HOME" else -1.0
    dk_gap_val = round(float(dk_src["gap"]) * sign_mult, 1) if (dk_src and dk_src.get("gap") is not None) else 0.0
    ci_gap_val = round(float(ci_src["gap"]) * sign_mult, 1) if (ci_src and ci_src.get("gap") is not None) else 0.0
    pk_gap_val = round(float(pk_src["gap"]) * sign_mult, 1) if (pk_src and pk_src.get("gap") is not None) else 0.0

    algo_list = [
        {"label": "XGBoost Gradient Boosting", "prob_pct": round(xgb_prob * 100.0, 1)},
        {"label": "Random Forest Ensemble", "prob_pct": round(rf_prob * 100.0, 1)},
        {"label": "Decision Tree Rules", "prob_pct": round(dt_prob * 100.0, 1)},
        {"label": "K-Nearest Neighbors (KNN)", "prob_pct": round(knn_prob * 100.0, 1)},
    ]
    tooltip = (
        f"4-Model Splits Sniper ({action_label} on {pick_display}): "
        f"XGB {xgb_prob * 100:.1f}%, RF {rf_prob * 100:.1f}%, "
        f"DT {dt_prob * 100:.1f}%, KNN {knn_prob * 100:.1f}% "
        f"(Mix {ensemble_prob * 100:.1f}%)"
    )

    return {
        "market_type": market_type,
        "market_label": market_label,
        "bet_side": bet_side,
        "bet_team": bet_team,
        "bet_line": bet_line,
        "side_reason": side_reason,
        "prob": primary_prob,
        "prob_pct": prob_pct_num,
        "prob_pct_str": f"{prob_pct_num:.1f}%",
        "prob_int": int(round(primary_prob * 100)),
        "thresh": thresh,
        "thresh_pct": thresh_pct_num,
        "thresh_pct_str": f"{thresh_pct_num}%",
        "score_10": score_10,
        "score_10_label": f"{score_10:.1f}",
        "ensemble_prob": ensemble_prob,
        "ensemble_pct": f"{ensemble_prob * 100:.1f}%",
        "ensemble_score_10": ensemble_score_10,
        "xgb_pct": f"{xgb_prob * 100:.1f}%",
        "rf_pct": f"{rf_prob * 100:.1f}%",
        "dt_pct": f"{dt_prob * 100:.1f}%",
        "knn_pct": f"{knn_prob * 100:.1f}%",
        "algo_list": algo_list,
        "tier": tier,
        "is_strong": tier in ("strong", "bet"),
        "is_lean": tier == "lean",
        "is_qualifying": is_qualifying,
        "action_label": action_label,
        "short_badge": short_badge,
        "badge_class": badge_class,
        "tooltip": tooltip,
        "unit_size": unit_size,
        "unit_label": unit_label,
        "pick_label": pick_label,
        "pick_display": pick_display,
        "dk_gap": dk_gap_val,
        "circa_gap": ci_gap_val,
        "pk_gap": pk_gap_val,
        "sources_agreeing": src_cnt,
        "is_win": is_win,
        "is_loss": is_loss,
    }


def attach_sniper_predictions(rows):
    """
    Batch-evaluates the 4-model Splits Sniper Mixture (XGBoost, Random Forest, Decision Tree, KNN)
    across all board rows and returns summary statistics for the board metric header.
    """
    summary = {
        "sniper_count": 0,
        "sniper_strong_count": 0,
        "sniper_wins": 0,
        "sniper_losses": 0,
        "sniper_pct": "-",
        "sniper_net_units": 0.0,
        "sniper_units_label": "+0.0u",
        "sniper_games_list": [],
    }
    if not rows:
        return summary

    ml_bundle = get_sniper_bundle("ml")
    sp_bundle = get_sniper_bundle("spread")
    if not ml_bundle and not sp_bundle:
        return summary

    game_ids = [r.get("id") for r in rows if r.get("id") is not None]
    raw_by_id = _fetch_raw_features_for_ids(game_ids)

    # Collect feature rows for batch evaluation per bundle
    tasks = {"ml": [], "spread": []}
    for row in rows:
        gid = row.get("id")
        raw = raw_by_id.get(gid) or {
            "id": gid,
            "sport": row.get("sport_prefix") or row.get("sport"),
        }
        for mkt in row.get("markets", []):
            mkey = mkt.get("key")
            if not mkt.get("sharp_pick") or mkt.get("combined_gap") is None:
                mkt["sniper"] = None
                continue
            b_key = "ml" if mkey == "moneyline" else "spread"
            bundle = ml_bundle if b_key == "ml" else sp_bundle
            if not bundle:
                mkt["sniper"] = None
                continue
            feat_row = _build_feature_row(raw, mkt, market_type=b_key)
            tasks[b_key].append((row, mkt, feat_row))

    for b_key, items in tasks.items():
        if not items:
            continue
        bundle = ml_bundle if b_key == "ml" else sp_bundle
        if not bundle:
            continue
        feat_cols = bundle.get("feature_columns", FEATURE_COLUMNS)
        df_feats = pd.DataFrame([{c: it[2].get(c, 0.0) for c in feat_cols} for it in items])[feat_cols].fillna(0.0)
        scaler = bundle.get("scaler")
        X_scaled = scaler.transform(df_feats) if scaler is not None else df_feats.values

        models_dict = bundle.get("models", {})
        xgb_m = models_dict.get("XGBoost Gradient Boosting", (None,))[0]
        rf_m = models_dict.get("Random Forest", (None,))[0]
        dt_m = models_dict.get("Decision Tree", (None,))[0]
        knn_m = models_dict.get("K-Nearest Neighbors (KNN)", (None,))[0]

        n = len(items)
        xgb_probs = xgb_m.predict_proba(df_feats)[:, 1] if xgb_m is not None else np.full(n, 0.5)
        rf_probs = rf_m.predict_proba(df_feats)[:, 1] if rf_m is not None else xgb_probs
        dt_probs = dt_m.predict_proba(df_feats)[:, 1] if dt_m is not None else xgb_probs
        knn_probs = knn_m.predict_proba(X_scaled)[:, 1] if knn_m is not None else xgb_probs
        thresh = float(bundle.get("best_sniper_thresh", 0.70 if b_key == "ml" else 0.65))

        for idx, (row, mkt, feat_row) in enumerate(items):
            res = _format_sniper_result(
                float(xgb_probs[idx]),
                float(rf_probs[idx]),
                float(dt_probs[idx]),
                float(knn_probs[idx]),
                thresh,
                mkt,
                b_key,
                feat_row=feat_row,
                away_team=row.get("away_team"),
                home_team=row.get("home_team"),
            )
            mkt["sniper"] = res

    # Roll up row-level best Sniper signal and board summary metrics
    for row in rows:
        best = None
        for mkt in row.get("markets", []):
            s = mkt.get("sniper")
            if not s:
                continue
            if best is None or (s["is_qualifying"] and not best["is_qualifying"]) or (
                s["is_qualifying"] == best["is_qualifying"] and s["prob"] > best["prob"]
            ):
                best = s
        row["sniper_best"] = best
        row["sniper_max_prob"] = best["prob"] if best else 0.0
        row["sniper_max_score_10"] = best["score_10"] if best else 0.0
        row["has_sniper_bet"] = bool(best and best["is_qualifying"])

        if best and best["is_qualifying"]:
            summary["sniper_count"] += 1
            if best["tier"] == "strong":
                summary["sniper_strong_count"] += 1
            summary["sniper_games_list"].append({
                "game_id": row.get("id"),
                "label": f"{row.get('away_team')} @ {row.get('home_team')} → {best['pick_display']} ({best['prob_pct_str']})",
            })
            if best["is_win"]:
                summary["sniper_wins"] += 1
                summary["sniper_net_units"] += 0.9091 * best["unit_size"]
            elif best["is_loss"]:
                summary["sniper_losses"] += 1
                summary["sniper_net_units"] -= 1.0 * best["unit_size"]

    total_graded = summary["sniper_wins"] + summary["sniper_losses"]
    if total_graded > 0:
        summary["sniper_pct"] = f"{(summary['sniper_wins'] / total_graded) * 100:.1f}%"
    net_u = summary["sniper_net_units"]
    summary["sniper_units_label"] = f"{net_u:+.1f}u"
    return summary


def predict_game_sniper_detail(game_id, board_row=None):
    """
    Runs detailed single-game Sniper inference (matching training/train_splits_sniper_model.py --predict-game <id>)
    and returns structured JSON + formatted CLI report for the UI modal.
    """
    raw_map = _fetch_raw_features_for_ids([game_id])
    raw = raw_map.get(game_id)
    if not raw:
        return {"ok": False, "status": "error", "error": f"Game #{game_id} not found in sports.data."}

    if board_row is None:
        from sports.board import normalize_board_row
        board_row = normalize_board_row(raw)

    sport = str(raw.get("sport") or "").upper()
    away = board_row.get("away_team") or raw.get("away_team") or "Away"
    home = board_row.get("home_team") or raw.get("home_team") or "Home"
    dt_obj = raw.get("date")
    date_str = dt_obj.strftime("%Y-%m-%d %I:%M %p") if dt_obj else "Unknown"

    vol = max(float(raw.get("wager_sum") or 0.0), float(raw.get("total_wagered_pk") or 0.0))
    log_vol = math.log1p(vol)
    num_bets = int(raw.get("num_bets_pk") or 0)
    avg_bet_size = vol / num_bets if num_bets > 0 else 0.0

    markets_info = []
    for m_type, bundle_key, label in (("spread", "spread", "Spread"), ("ml", "ml", "Moneyline")):
        bundle = get_sniper_bundle(bundle_key)
        if not bundle:
            continue
        target_key = "moneyline" if m_type == "ml" else "spread"
        mkt_dict = next((m for m in board_row.get("markets", []) if m.get("key") == target_key), None)
        if not mkt_dict or not mkt_dict.get("sharp_pick"):
            continue

        feat_row = _build_feature_row(raw, mkt_dict, market_type=bundle_key)
        feat_cols = bundle.get("feature_columns", FEATURE_COLUMNS)
        df_feat = pd.DataFrame([{c: feat_row.get(c, 0.0) for c in feat_cols}])[feat_cols].fillna(0.0)
        scaler = bundle.get("scaler")
        X_scaled = scaler.transform(df_feat) if scaler is not None else df_feat.values

        models_dict = bundle.get("models", {})
        xgb_m = models_dict.get("XGBoost Gradient Boosting", (None,))[0]
        rf_m = models_dict.get("Random Forest", (None,))[0]
        dt_m = models_dict.get("Decision Tree", (None,))[0]
        knn_m = models_dict.get("K-Nearest Neighbors (KNN)", (None,))[0]

        xgb_p = float(xgb_m.predict_proba(df_feat)[:, 1][0]) if xgb_m is not None else 0.5
        rf_p = float(rf_m.predict_proba(df_feat)[:, 1][0]) if rf_m is not None else xgb_p
        dt_p = float(dt_m.predict_proba(df_feat)[:, 1][0]) if dt_m is not None else xgb_p
        knn_p = float(knn_m.predict_proba(X_scaled)[:, 1][0]) if knn_m is not None else xgb_p
        thresh = float(bundle.get("best_sniper_thresh", 0.75 if bundle_key == "ml" else 0.65))

        res = _format_sniper_result(
            xgb_p,
            rf_p,
            dt_p,
            knn_p,
            thresh,
            mkt_dict,
            bundle_key,
            feat_row=feat_row,
            away_team=away,
            home_team=home,
        )
        res["market_label"] = label
        markets_info.append(res)

    primary = markets_info[0] if markets_info else None
    if len(markets_info) > 1 and markets_info[1]["prob"] > markets_info[0]["prob"]:
        primary = markets_info[1]

    cli_lines = [
        "=" * 72,
        f"🎯 BETSY SNIPER INFERENCE: Game #{game_id}",
        f"Matchup : [{sport}] {away} (AWAY) @ {home} (HOME) ({date_str})",
        f"Volume  : ${vol:,.0f} (Log: {log_vol:.2f}, Avg Bet: ${avg_bet_size:.1f}, Bets: {num_bets})",
        "=" * 72,
    ]
    for m in markets_info:
        cli_lines.extend([
            f"[{m['market_label'].upper()} MARKET] 👉 RECOMMENDED SIDE: {m['pick_display']}",
            f"  • Why this side?            : {m['side_reason']}",
            f"  • XGBoost Gradient Boosting : {m['xgb_pct']} (Primary Sniper Score: {m['score_10_label']}/10)",
            f"  • Random Forest Ensemble    : {m['rf_pct']}",
            f"  • Decision Tree Rules       : {m['dt_pct']}",
            f"  • K-Nearest Neighbors (KNN) : {m['knn_pct']}",
            f"  • 4-Model Mixture Consensus : {m['ensemble_pct']} ({m['ensemble_score_10']:.1f}/10)",
            f"  • Sniper Threshold          : {m['thresh_pct_str']}",
            f"  • Action & Sizing           : {m['action_label']} → {m['pick_display']} ({m['unit_label']})",
            "-" * 72,
        ])

    return {
        "ok": True,
        "status": "ok",
        "game_id": game_id,
        "sport": sport,
        "away_team": away,
        "home_team": home,
        "matchup": f"{away} @ {home}",
        "date": date_str,
        "date_str": date_str,
        "cli_command": f"python3 training/train_splits_sniper_model.py --predict-game {game_id}",
        "volume": f"${vol:,.0f}",
        "num_bets": num_bets,
        "avg_bet_size": f"${avg_bet_size:,.1f}",
        "div_circa_dk_cash": float(raw.get("divergence_circa_dk_sp_cash") or 0.0),
        "velocity_2h": float(raw.get("velocity_sp_gap_2h") or 0.0),
        "rlm_force": float(raw.get("rlm_force_sp") or 0.0),
        "whale_flip": bool(raw.get("whale_flip_sp") or raw.get("whale_flip_ml")),
        "steam_move": bool(raw.get("is_steam_move_sp")),
        "markets": markets_info,
        "candidates": markets_info,
        "primary": primary,
        "best": primary,
        "cli_output": "\n".join(cli_lines),
    }
